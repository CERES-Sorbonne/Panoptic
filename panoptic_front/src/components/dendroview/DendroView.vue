<!--
  Cluster map view: the collection's distinct images laid out as a dendrogram of visual
  similarity. This component fetches and caches the tree, adapts Panoptic's slot selection to
  the tree, and hosts the toolbar and the grid. Grouping and sort of the collection are ignored.
-->
<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { CollectionManager } from '@/core/CollectionManager'
import { DendroOptions, ViewState } from '@/data/models'
import { createDendroOptions } from '@/data/lib/builders'
import { apiGetDendroTree } from '@/data/api/projectApi'
import { useDataStore } from '@/data/stores/dataStore'
import { useMediaStore } from '@/data/stores/mediaStore'
import NumText from '@/components/utils/NumText.vue'
import DendroGrid from './DendroGrid.vue'
import DendroToolbar from './DendroToolbar.vue'
import { DendroResponse, DendroTree, parseResponse, STATUS_NO_SCIPY, STATUS_NO_VECTORS } from './dendroTree'
import { buildRequest, DendroRequest, pickedCount, pickedPrefix, requestKey, slotsOfNodes } from './dendroSelection'
import { NavPrefs } from './dendroNav'

const TOOLBAR_HEIGHT = 28
const DEBOUNCE_MS = 300
const CACHE_SIZE = 3

// Shared by every DendroView: the last few parsed answers, newest last.
const cache: { key: string; res: DendroResponse }[] = []
function cacheGet(key: string) {
    const i = cache.findIndex(e => e.key === key)
    if (i < 0) return null
    const [e] = cache.splice(i, 1)
    cache.push(e)
    return e.res
}
function cachePut(key: string, res: DendroResponse) {
    const i = cache.findIndex(e => e.key === key)
    if (i >= 0) cache.splice(i, 1)
    cache.push({ key, res })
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
    let res = useForce ? null : cacheGet(key)
    if (!res) {
        if (!tree.value || state.value !== 'ready') state.value = 'computing'
        computingCount.value = req.sha1s.length
        loading.value = true
        try {
            res = parseResponse(await apiGetDendroTree(vt, req.sha1s, useForce))
        } catch (e) {
            if (my === token) { state.value = 'error'; loading.value = false }
            return
        }
        if (my === token) loading.value = false
        if (my !== token) return
        if (res.status === 0 && res.tree) cachePut(key, res)
    }
    if (my !== token) return
    request.value = req
    response.value = res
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

const busy = computed(() => loading.value)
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

// ── Grid actions ─────────────────────────────────────────────────────────────
const grid = ref<InstanceType<typeof DendroGrid> | null>(null)
const flat = ref(false)

const gridHeight = computed(() => Math.max(0, props.height - TOOLBAR_HEIGHT))
</script>

<template>
    <div class="dendro-view" :style="{ width: props.width + 'px', height: props.height + 'px' }">
        <DendroToolbar :options="options" :vector-types="media.vectorTypes" :total="total" :missing="missing"
            :selected="selectedCount" :busy="busy" :flat="flat"
            @recompute="recompute" @clear-selection="clearSelection"
            @flatten="grid?.toggleFlat()" @top="grid?.goTop()" />

        <DendroGrid v-if="state === 'ready' && tree" ref="grid" :tree="tree" :prefs="prefs" :cover="options.cover"
            :show-count="options.showCount" :minimap="options.minimap" :thumb-url="thumbUrl" :selection="selection"
            :selection-version="selVersion" :width="props.width" :height="gridHeight" @flat="flat = $event" />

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
