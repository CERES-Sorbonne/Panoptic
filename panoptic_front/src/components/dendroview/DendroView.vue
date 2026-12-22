<!--
  Cluster map view: the collection's distinct images laid out as a dendrogram of visual
  similarity. This component fetches and caches the tree, adapts Panoptic's slot selection to
  the tree, and hosts the toolbar and the grid. Grouping and sort of the collection are ignored.
  Concept arrangement: the selection becomes examples A (left) or B (right), the server scores
  every image between them, and the maps rank their groups by that score (dendroConcept.ts).
-->
<script setup lang="ts">
import { computed, onBeforeUnmount, provide, ref, shallowRef, watch } from 'vue'
import { Property } from '@/data/models'
import { useRowEntryStore } from '@/data/composables/useRows'
import { emptyInstanceEntry } from '@/data/stores/instanceStore'
import TreePropertyInput from '@/components/scrollers/tree/TreePropertyInput.vue'
import type { FlatTile } from './dendroFlat'
import { CollectionManager } from '@/core/CollectionManager'
import { DendroOptions, ViewState } from '@/data/models'
import { createDendroOptions } from '@/data/lib/builders'
import { apiGetDendroScore, apiGetDendroTree } from '@/data/api/projectApi'
import { useDataStore } from '@/data/stores/dataStore'
import { useMediaStore } from '@/data/stores/mediaStore'
import { Instance } from '@/data/models'
import { newZoomOwner, zoomModal } from '@/components/modals/zoomModal'
import NumText from '@/components/utils/NumText.vue'
import InstanceData from '@/components/data/InstanceData.vue'
import DendroGrid from './DendroGrid.vue'
import DendroToolbar from './DendroToolbar.vue'
import DendroProgress from './DendroProgress.vue'
import { cancelJob, DendroJob, endJob, newJob, pollJob, setFraction, startStep } from './dendroJob'
import { DendroResponse, DendroTree, parseResponse, STATUS_NO_SCIPY, STATUS_NO_VECTORS } from './dendroTree'
import { leafSlots, buildRequest, DendroRequest, pickedCount, pickedPrefix, requestKey, slotsOfNodes } from './dendroSelection'
import { NavPrefs } from './dendroNav'
import { SIMILAR_COUNT } from './dendroFlat'
import { useActionStore } from '@/data/stores/actionStore'
import { levelContext } from '@/core/group/convertGroupResult'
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
    /** Shown over the images of the flat plane when they are big enough. */
    properties?: Property[]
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
type State = 'idle' | 'empty' | 'no_vector_type' | 'no_vectors' | 'scipy_missing' | 'error' | 'cancelled' | 'computing' | 'ready'
const state = ref<State>('idle')
const request = shallowRef<DendroRequest | null>(null)
const response = shallowRef<DendroResponse | null>(null)
const tree = computed<DendroTree | null>(() => response.value?.tree ?? null)
const treeKey = ref<string | null>(null)
const computingCount = ref(0)
const loading = ref(false)
// the running tree load, shown with its steps (null when none)
const job = shallowRef<DendroJob | null>(null)

const forceTick = ref(0)
let force = false
let token = 0
let timer: ReturnType<typeof setTimeout> | null = null

async function load() {
    const my = ++token
    if (job.value) { cancelJob(job.value); job.value = null }   // a newer request replaces it
    loading.value = false
    const vt = vectorTypeId.value
    if (vt === null) { state.value = 'no_vector_type'; return }
    const col = props.collection.col
    // the content whose vector stands for a slot: a file row is a content; an instance row
    // holds its cover's content id in `parents`, a subimage row its root's (vectors are per image)
    const ids = col.instanceIds(), parents = col.parents()
    const contentOf = props.collection.rowKind === 'file' ? (s: number) => ids[s] : (s: number) => parents[s]
    const req = buildRequest(props.collection.result?.root?.slots ?? [], contentOf)
    if (req.ids.length === 0) {
        request.value = req; response.value = null; state.value = 'empty'
        return
    }
    const key = requestKey(vt, req.ids)
    const useForce = force
    force = false
    let got = useForce ? null : cacheGet(key)
    if (!got) {
        if (!tree.value || state.value !== 'ready') state.value = 'computing'
        computingCount.value = req.ids.length
        loading.value = true
        const j = newJob(req.ids.length)
        job.value = j
        startStep(j, 'send')
        const stopPoll = pollJob(j)
        try {
            const r = await apiGetDendroTree(vt, req.ids, useForce, {
                job: j.id,
                signal: j.controller.signal,
                onUpload: f => setFraction(j, 'send', f),
                onDownload: f => {
                    if (j.status !== 'running') return
                    startStep(j, 'receive')
                    setFraction(j, 'receive', f)
                },
            })
            stopPoll()
            if (j.status !== 'running') return
            startStep(j, 'display')
            await new Promise(r => setTimeout(r))   // let the panel show the step before parsing
            got = { res: parseResponse(r.data), treeKey: r.key }
            endJob(j, 'done')
        } catch (e) {
            stopPoll()
            if (j.status === 'running') endJob(j, 'failed')
            if (my === token) {
                state.value = j.status === 'cancelled' ? (tree.value ? 'ready' : 'cancelled') : 'error'
                loading.value = false
                job.value = null
            }
            return
        }
        if (job.value === j) job.value = null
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

onBeforeUnmount(() => { if (job.value) cancelJob(job.value) })

function cancelLoad() {
    if (job.value) cancelJob(job.value)
}

function retry() {
    forceTick.value++
}

function recompute() {
    force = true
    forceTick.value++
}

const busy = computed(() => loading.value || scoring.value || similarBusy.value)
const total = computed(() => tree.value?.n ?? 0)
const missing = computed(() => (response.value?.nMissing ?? 0) + (request.value?.noContent ?? 0))

// ── Grid inputs ──────────────────────────────────────────────────────────────
const prefs = computed<NavPrefs>(() => ({
    cellSize: props.view.imageSize,
    gap: options.value.gap,
    fill: options.value.fill,
    groups: options.value.groups,
    split: options.value.split,
}))

// Space held over a cell: the zoom modal (as cmd over a tree scroller image) on the shown image
const zoomOwner = newZoomOwner()
function zoomLeaf(leaf: number) {
    const t = tree.value, r = request.value
    const slots = t && r && leaf >= 0 ? leafSlots(t, r, leaf) : null
    const id = slots?.length ? props.collection.col.instanceIds()[slots[0]] : undefined
    if (id === undefined) { zoomModal.hide(zoomOwner); return }
    if (!(zoomModal.open && zoomModal.owner === zoomOwner && zoomModal.image?.id === id))
        zoomModal.show({ id } as Instance, zoomOwner, props.collection.rowKind)
}
onBeforeUnmount(() => zoomModal.hide(zoomOwner))
// the modal reads the image from the row entries: load the zoomed one
const zoomedId = computed(() => zoomModal.open && zoomModal.owner === zoomOwner ? zoomModal.image?.id : null)

// the content of request group k: the one of its first slot (all its slots share the content)
function contentOfGroup(r: DendroRequest, k: number): number | null {
    return props.collection.col.contentOf(r.slots[r.offsets[k]])
}

function thumbUrl(leaf: number, px: number): string {
    const t = tree.value, r = request.value
    if (!t || !r) return ''
    return data.baseImgUrl + 'by_size/' + contentOfGroup(r, t.leafSrc[leaf]) + '?size=' + px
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

// ── Similar images ───────────────────────────────────────────────────────────
// The similarity plugin function ranks the images like one; the grid lays them out around it.
const actions = useActionStore()
const similarBusy = ref(false)
const similarError = ref(false)
let similarToken = 0
// the full ranking of the last search; the map shows its first similarCount images
let similarRanked: number[] | null = null
// the image of the last search and how many results it asked for
let similarQuery = { leaf: -1, asked: 0 }
watch(tree, () => { similarToken++; similarBusy.value = false; similarRanked = null })
const similarCount = computed(() => options.value.similarCount ?? SIMILAR_COUNT)
function drawSimilar() {
    if (similarRanked) grid.value?.showSimilar(similarRanked.slice(0, similarCount.value))
}
// a new count redraws the open similar map from the same ranking (no new search)
// a smaller count redraws from the same ranking; a larger one than was asked searches again
watch(similarCount, n => {
    if (!similar.value) return
    if (n > similarQuery.asked && similarQuery.leaf >= 0) showSimilar(similarQuery.leaf)
    else drawSimilar()
})

// leaf of each content of the tree (built on demand)
let leafIndex: { t: DendroTree; map: Map<number, number> } | null = null
function leafOfContent(contentId: number): number | undefined {
    const t = tree.value, r = request.value
    if (!t || !r) return undefined
    if (leafIndex?.t !== t) {
        const map = new Map<number, number>()
        for (let leaf = 0; leaf < t.n; leaf++) {
            const c = contentOfGroup(r, t.leafSrc[leaf])
            if (c !== null) map.set(c, leaf)
        }
        leafIndex = { t, map }
    }
    return leafIndex.map.get(contentId)
}

// the image to search from: the one selected image, else the highlighted one
function similarSource(): number {
    const t = tree.value, r = request.value
    if (!t || !r) return -1
    if (selectedCount.value > 0) {
        const runs = pickedRuns(prefix.value)
        if (runs.length === 1 && runs[0][1] - runs[0][0] === 1) return t.order[runs[0][0]]
    }
    return grid.value?.hiLeaf() ?? -1
}

async function showSimilar(leaf = similarSource()) {
    const t = tree.value, r = request.value
    if (!t || !r || leaf < 0 || !actions.hasSimilaryFunction) return
    const slots = leafSlots(t, r, leaf)
    const id = slots.length ? props.collection.col.instanceIds()[slots[0]] : undefined
    if (id === undefined) return
    const my = ++similarToken
    similarBusy.value = true
    similarError.value = false
    try {
        const func = actions.defaultActions['similar']
        const ctx = levelContext(props.collection.rowKind, [id], actions.getContext(func))
        // ask the plugin for as many results as the map shows (PanopticML: max_results)
        const asked = similarCount.value
        if (actions.index[func]?.params.some(q => q.name === 'max_results'))
            ctx.uiInputs = { ...ctx.uiInputs, max_results: asked }
        const res = await actions.getSimilarImages(ctx)
        if (my !== similarToken || tree.value !== t) return
        const g = res?.groups?.[0]
        if (!g) throw new Error('dendro: no similar result')
        // rank by score when there are scores, else keep the order given
        let contents: (number | null)[]
        if (g.ids) {
            const col = props.collection.col
            contents = g.ids.map(i => { const s = col.slotMap.get(i); return s === undefined ? null : col.contentOf(s) })
        } else contents = g.contentIds ?? []
        const order = contents.map((_, i) => i)
        if (g.scores) {
            const v = g.scores.values, dir = g.scores.maxIsBest ? -1 : 1
            order.sort((a, b) => (v[a] - v[b]) * dir)
        }
        const seen = new Set<number>([leaf]), ranked = [leaf]
        for (const i of order) {
            const c = contents[i]
            const l = c != null ? leafOfContent(c) : undefined
            if (l === undefined || seen.has(l)) continue
            seen.add(l); ranked.push(l)
        }
        similarRanked = ranked
        similarQuery = { leaf, asked }
        drawSimilar()
    } catch (e) {
        if (my === similarToken) similarError.value = true
    } finally {
        if (my === similarToken) similarBusy.value = false
    }
}

// ── Properties over the flat plane ───────────────────────────────────────────
provide('inputKey', 'dendro-flat')
const rowEntries = useRowEntryStore()
const shownProps = computed(() => props.properties ?? [])
const propIds = computed(() => shownProps.value.map(p => p.id))
// the instance a leaf stands for (its first row)
function leafId(leaf: number): number | undefined {
    const t = tree.value, r = request.value
    if (!t || !r) return undefined
    const slots = leafSlots(t, r, leaf)
    return slots.length ? props.collection.col.instanceIds()[slots[0]] : undefined
}
const tiles = shallowRef<FlatTile[]>([])
const tileIds = computed(() => tiles.value.map(t => leafId(t.leaf)).filter((v): v is number => v !== undefined))
function entryOf(leaf: number) {
    const id = leafId(leaf)
    return id === undefined ? null : rowEntries.instanceData[id] ?? emptyInstanceEntry(id)
}

// ── Grid actions ─────────────────────────────────────────────────────────────
const grid = ref<InstanceType<typeof DendroGrid> | null>(null)
const flat = ref(false)
// the open flat plane is a similar map
const similar = computed(() => flat.value && !!grid.value?.isSimilar())

const gridHeight = computed(() => Math.max(0, props.height - TOOLBAR_HEIGHT))
</script>

<template>
    <div class="dendro-view" :style="{ width: props.width + 'px', height: props.height + 'px' }">
        <DendroToolbar :options="options" :vector-types="media.vectorTypes" :total="total" :missing="missing"
            :selected="selectedCount" :busy="busy" :flat="flat"
            :concept="conceptInfo" :pending-b="pendingNeg ? runsCount(pendingNeg) : 0" :concept-error="conceptError"
            @concept="onConcept" @clear-concept="clearConcept" @grow="grow"
            @recompute="recompute" @clear-selection="clearSelection"
            :can-similar="actions.hasSimilaryFunction" :similar-error="similarError"
            @flatten="grid?.toggleFlat()" @top="grid?.goTop()" @similar="showSimilar()" />

        <InstanceData v-if="tileIds.length && shownProps.length" :instance-ids="tileIds" :prop-ids="propIds" />
        <InstanceData v-if="zoomedId != null" :instance-ids="[zoomedId]" :prop-ids="[]" />
        <DendroGrid v-if="state === 'ready' && tree" ref="grid" :tree="tree" :prefs="prefs" :cover="options.cover"
            :show-count="options.showCount" :boxes="options.boxes ?? 0" :minimap="options.minimap" :thumb-url="thumbUrl" :selection="selection"
            :score="score" :selection-version="selVersion" :width="props.width" :height="gridHeight" @flat="flat = $event" @zoom="zoomLeaf" @similar="showSimilar" @tiles="tiles = $event">
            <template #flat-tile="{ tile }">
                <div v-if="shownProps.length && entryOf(tile.leaf)" class="tile-box"
                    :style="{ left: tile.x + 'px', top: tile.y + 'px', width: tile.size + 'px', height: tile.size + 'px' }">
                    <div class="tile-props">
                        <TreePropertyInput v-for="p in shownProps" :key="p.id" :group-id="0" input-key="dendro-flat"
                            :property="p" :instance="entryOf(tile.leaf)!" />
                    </div>
                </div>
            </template>
        </DendroGrid>

        <div v-else class="message" :style="{ height: gridHeight + 'px' }">
            <template v-if="state === 'no_vector_type'">
                <div class="message-title">{{ $t('main.dendro.no_vector_type') }}</div>
                <div class="message-hint">{{ $t('main.dendro.no_vector_type_hint') }}</div>
            </template>
            <div v-else-if="state === 'no_vectors'" class="message-hint">{{ $t('main.dendro.no_vectors') }}</div>
            <div v-else-if="state === 'scipy_missing'" class="message-hint">{{ $t('main.dendro.scipy_missing') }}</div>
            <div v-else-if="state === 'empty'" class="message-title">{{ $t('main.dendro.empty') }}</div>
            <div v-else-if="state === 'error'" class="message-hint">{{ $t('main.dendro.error') }}</div>
            <template v-else-if="state === 'cancelled'">
                <div class="message-title">{{ $t('main.dendro.progress.cancelled') }}</div>
                <button class="btn btn-sm btn-outline-secondary mt-1" @click="retry">{{ $t('main.dendro.progress.retry') }}</button>
            </template>
            <DendroProgress v-else-if="state === 'computing' && job" :job="job" @cancel="cancelLoad" />
            <div v-else-if="state === 'computing'" class="message-hint">
                <NumText keypath="main.dendro.computing" :values="{ count: computingCount }" />
            </div>
        </div>
        <!-- recompute over a shown tree: the panel floats over it -->
        <div v-if="state === 'ready' && job" class="progress-float">
            <DendroProgress :job="job" @cancel="cancelLoad" />
        </div>
    </div>
</template>

<style scoped>
.dendro-view {
    position: relative;
    display: flex;
    flex-direction: column;
    min-width: 0;
    overflow: hidden;
}

.progress-float {
    position: absolute;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    background: rgba(255, 255, 255, 0.5);
    z-index: 5;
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
.tile-box {
    position: absolute;
    display: flex;
    flex-direction: column;
    justify-content: flex-end;
    overflow: hidden;
    pointer-events: none;
}
.tile-props {
    width: 100%;
    max-height: 100%;
    overflow: hidden;
    pointer-events: auto;
    background: rgba(255, 255, 255, 0.85);
    font-size: 11px;
}
</style>
