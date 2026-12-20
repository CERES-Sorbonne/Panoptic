<!-- The cluster map: draws nav.cells() and forwards pointer, wheel and key input to DendroNav.
     All data comes in props (no stores), so a scratch harness can mount it. -->
<script setup lang="ts">
import { computed, markRaw, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import NumText from '@/components/utils/NumText.vue'
import wTT from '@/components/tooltips/withToolTip.vue'
import DendroCrumbs from './DendroCrumbs.vue'
import DendroMinimap from './DendroMinimap.vue'
import { DendroNav, NavPrefs, NavSelection } from './dendroNav'
import { DendroTree, size } from './dendroTree'
import { growPick } from './dendroConcept'
import { cellAt, cellRect } from './dendroScreen'
import { preload } from './thumbCache'

const props = defineProps<{
    tree: DendroTree
    prefs: NavPrefs
    cover: boolean
    showCount: boolean
    /** Minimap size in px; 0 hides it. */
    minimap: number
    thumbUrl: (leaf: number, px: number) => string
    selection: NavSelection & { set(nodes: number[], on: boolean): void }
    /** Concept score of a node: maps are ranked by it (A left, B right). null: tree layout. */
    score: ((v: number) => number) | null
    selectionVersion: number
    width: number
    height: number
}>()

const emits = defineEmits<{
    /** The flat plane was opened or closed. */
    (e: 'flat', on: boolean): void
}>()

const root = ref<HTMLElement | null>(null)
/** The cell area below the header: the nav box and every pointer coordinate are relative to it. */
const area = ref<HTMLElement | null>(null)
const HEADER = 40
const box = () => ({ width: props.width, height: Math.max(0, props.height - HEADER) })
const layer = ref<HTMLElement | null>(null)
const version = ref(0)

function makeNav() {
    const n = markRaw(new DendroNav(props.tree, { ...props.prefs }, box(), props.selection))
    n.setScore(props.score)
    return n
}
const nav = shallowRef(makeNav())

// run a nav call; when the view changed, redraw (and play the zoom when the level changed)
function run(changed: boolean) {
    if (!changed) return
    version.value++
    const z = nav.value.lastZoom
    if (z) {
        nav.value.lastZoom = null
        const el = layer.value
        if (el) {
            el.classList.remove('zoomIn', 'zoomOut')
            void el.offsetWidth
            el.classList.add(z === 'in' ? 'zoomIn' : 'zoomOut')
        }
    }
}

watch(() => props.tree, () => { nav.value = makeNav(); version.value++ })
watch(() => props.prefs, p => { nav.value.setPrefs({ ...p }); version.value++ }, { deep: true })
watch(() => [props.width, props.height], () => { nav.value.setBox(box()); version.value++ })
watch(() => props.score, sc => { nav.value.setScore(sc); version.value++ })

const screen = computed(() => (version.value, nav.value.screen))
const cells = computed(() => (version.value, props.selectionVersion, nav.value.cells()))
const hud = computed(() => (version.value, nav.value.hud()))
const mouseMode = computed(() => (version.value, nav.value.mouseMode()))
const isFlat = computed(() => (version.value, !!nav.value.flat))
const helpKey = computed(() => (isFlat.value ? 'main.dendro.help_flat' : mouseMode.value ? 'main.dendro.help_mouse' : 'main.dendro.help_keys'))
watch(isFlat, v => emits('flat', v))

const dpr = () => window.devicePixelRatio || 1
const thumbPx = computed(() => 2 ** Math.ceil(Math.log2(Math.max(128, screen.value.cs * dpr()))))

const rects = computed(() => {
    const s = screen.value
    return cells.value.map(c => {
        const r = cellRect(s, c.i)
        return { left: r.left + 'px', top: r.top + 'px', width: r.size + 'px', height: r.size + 'px' }
    })
})

// keep the next move's thumbnails decoded
let preloadTimer = 0
watch(version, () => {
    clearTimeout(preloadTimer)
    preloadTimer = window.setTimeout(() => {
        const px = thumbPx.value
        preload(nav.value.preloadLeaves().map(l => props.thumbUrl(l, px)))
    }, 0)
}, { immediate: true })

function offset(c: { i: number }): [number, number] {
    const s = screen.value
    return [(c.i % s.W) - s.hx, Math.floor(c.i / s.W) - s.hy]
}

// ---------- pointer (mouse mode: hover highlights, click selects, drag selects a rectangle) ----------
const rubber = ref<{ left: number; top: number; width: number; height: number; remove: boolean } | null>(null)
let drag: { x: number; y: number; remove: boolean; moved: boolean } | null = null

function local(e: PointerEvent | WheelEvent | MouseEvent): [number, number] {
    const r = area.value!.getBoundingClientRect()
    return [e.clientX - r.left, e.clientY - r.top]
}

function onCellClick(c: { i: number }) {
    if (nav.value.mouseMode()) return // handled by the pointer events
    const [sx, sy] = offset(c)
    run(nav.value.clickCell(sx, sy))
}

function onPointerDown(e: PointerEvent) {
    if (!nav.value.mouseMode() || e.button !== 0) return
    e.preventDefault() // no native image drag, no text selection
    root.value?.focus({ preventScroll: true })
    const [x, y] = local(e)
    drag = { x, y, remove: e.shiftKey, moved: false }
    root.value?.setPointerCapture(e.pointerId)
}

function onPointerMove(e: PointerEvent) {
    if (!nav.value.mouseMode()) return
    const [x, y] = local(e)
    if (!drag) {
        const c = cellAt(nav.value.screen, x, y)
        if (c) run(nav.value.hover(c[0], c[1]))
        return
    }
    if (!drag.moved && Math.hypot(x - drag.x, y - drag.y) < 6) return
    drag.moved = true
    rubber.value = { left: Math.min(drag.x, x), top: Math.min(drag.y, y), width: Math.abs(x - drag.x), height: Math.abs(y - drag.y), remove: drag.remove }
}

function setPicked(nodes: number[], on: boolean) {
    if (!nodes.length) return
    props.selection.set(nodes, on)
    version.value++
}

function onPointerUp(e: PointerEvent) {
    if (!drag) return
    const d = drag
    drag = null
    rubber.value = null
    const n = nav.value, s = n.screen
    const [x, y] = local(e)
    if (!d.moved) { // click: toggle the group under the pointer
        const c = cellAt(s, x, y)
        if (!c) return
        const g = n.groupAt(n.cam[0] + c[0], n.cam[1] + c[1])
        const cell = cells.value.find(v => v.node === g)
        if (g >= 0 && cell) setPicked([g], cell.picked < cell.size)
        return
    }
    // every cell the rectangle touches
    const a = cellAt(s, Math.max(Math.min(d.x, x), s.offX), Math.max(Math.min(d.y, y), s.offY))
    const b = cellAt(s, Math.min(Math.max(d.x, x), s.offX + s.W * s.cs - 1), Math.min(Math.max(d.y, y), s.offY + s.H * s.cs - 1))
    if (!a || !b) return
    setPicked(n.groupsInScreenRect(a, b), !d.remove)
}

function onPointerCancel() { drag = null; rubber.value = null }

function onPointerEnter() {
    const t = document.activeElement
    if (t && ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName)) return
    root.value?.focus({ preventScroll: true })
}

// one step per wheel gesture: trackpads send many small events
let wheelSum = 0, wheelQuiet = 0
function onWheel(e: WheelEvent) {
    const n = nav.value
    if (!n.mouseMode()) return
    e.preventDefault()
    const now = performance.now()
    if (now < wheelQuiet) return
    wheelSum += e.deltaY
    if (Math.abs(wheelSum) < 40) return
    const [x, y] = local(e)
    const c = cellAt(n.screen, x, y)
    let changed = c ? n.hover(c[0], c[1]) : false
    changed = (wheelSum < 0 ? n.deeper() : n.back()) || changed
    run(changed)
    wheelSum = 0
    wheelQuiet = now + 350
}

// ---------- keys (only while the view has focus) ----------
const REPEAT_MS = 160
const ACTIONS: Record<string, () => boolean> = {
    q: () => nav.value.pan(-1, 0), a: () => nav.value.pan(-1, 0), ArrowLeft: () => nav.value.pan(-1, 0),
    d: () => nav.value.pan(1, 0), ArrowRight: () => nav.value.pan(1, 0),
    z: () => nav.value.pan(0, -1), w: () => nav.value.pan(0, -1),
    s: () => nav.value.pan(0, 1),
}
const into = () => (nav.value.flat ? nav.value.leaveFlat(true) : nav.value.deeper())
const out = () => (nav.value.flat ? nav.value.leaveFlat(false) : nav.value.back())
const ONCE: Record<string, () => boolean> = {
    ArrowUp: into, Enter: into, ArrowDown: out, Backspace: out,
    Escape: () => !!nav.value.flat && nav.value.leaveFlat(false),
    f: () => nav.value.toggleFlat(),
    r: () => nav.value.goTo(0),
}
const held = new Map<string, number>()
const keyName = (e: KeyboardEvent) => (e.key.length === 1 ? e.key.toLowerCase() : e.key)

function onKeyDown(e: KeyboardEvent) {
    if (e.metaKey || e.ctrlKey || e.altKey) return
    const k = keyName(e)
    const once = ONCE[k]
    if (once) { e.preventDefault(); if (!e.repeat) run(once()); return }
    const act = ACTIONS[k]
    if (!act) return
    e.preventDefault()
    if (held.has(k)) return
    run(act())
    held.set(k, window.setInterval(() => run(act()), REPEAT_MS))
}
function onKeyUp(e: KeyboardEvent) {
    const k = keyName(e)
    clearInterval(held.get(k))
    held.delete(k)
}
function stopKeys() {
    for (const t of held.values()) clearInterval(t)
    held.clear()
}

onMounted(() => root.value?.addEventListener('wheel', onWheel, { passive: false }))
onBeforeUnmount(() => {
    root.value?.removeEventListener('wheel', onWheel)
    stopKeys()
    clearTimeout(preloadTimer)
})

function toggleFlat() { run(nav.value.toggleFlat()) }
function goTop() { run(nav.value.goTo(0)) }
// select one more column of this map: the unpicked groups with the highest concept score
function grow() {
    const sc = props.score, n = nav.value
    if (!sc || n.flat) return
    const t = props.tree
    setPicked(growPick(n.mapGroups(), sc, v => props.selection.picked(v) === size(t, v), n.here().rows), true)
}
defineExpose({ toggleFlat, goTop, grow })
</script>

<template>
    <div ref="root" class="dendro-grid" tabindex="0" :style="{ width: width + 'px', height: height + 'px', '--gap': prefs.gap + 'px' }"
        :class="{ nocount: !showCount, mouse: mouseMode }"
        @pointerdown="onPointerDown" @pointermove="onPointerMove" @pointerup="onPointerUp"
        @pointercancel="onPointerCancel" @pointerenter="onPointerEnter" @dragstart.prevent
        @keydown="onKeyDown" @keyup="onKeyUp" @blur="stopKeys">
        <div class="header" @pointerdown.stop>
            <div class="crumbs">
                <DendroCrumbs :nav="nav" :version="version" :thumb-url="thumbUrl" @changed="version++" />
            </div>
            <div class="hud">
                <NumText keypath="main.dendro.hud_level" :values="{ level: hud.level }" />
                <template v-if="hud.flat">
                    · <NumText keypath="main.dendro.hud_flat" :values="{ count: hud.flatCount.toLocaleString() }" />
                </template>
                <template v-if="hud.groupSize !== null">
                    · <NumText keypath="main.dendro.hud_group" :values="{ count: hud.groupSize.toLocaleString() }" />
                </template>
                <template v-if="!hud.flat">
                    · <NumText keypath="main.dendro.hud_map" :values="{ count: hud.groups.toLocaleString(), cols: hud.cols, rows: hud.rows }" />
                </template>
                · <NumText keypath="main.dendro.hud_cell" :values="{ x: hud.x, y: hud.y }" />
            </div>
            <wTT :message="helpKey" :click="false">
                <i class="bi bi-question-circle help-icon"></i>
            </wTT>
        </div>
        <div ref="area" class="area">
            <div ref="layer" class="layer">
                <div v-for="c in cells" :key="c.i" class="cell"
                    :class="{ off: c.node < 0, group: c.group, center: c.center, cover }"
                    :style="rects[c.i]" @click="onCellClick(c)">
                    <template v-if="c.node >= 0">
                        <img :src="thumbUrl(c.leaf, thumbPx)" decoding="sync" draggable="false" />
                        <span v-if="c.group" class="count num">{{ c.picked && c.picked < c.size ? c.picked.toLocaleString() + ' / ' : '' }}{{ c.size.toLocaleString() }}</span>
                        <span class="edge" :class="c.edges"></span>
                        <span class="pick" :class="{ all: c.picked > 0 && c.picked === c.size, some: c.picked > 0 && c.picked < c.size }"
                            :style="{ '--f': c.size ? c.picked / c.size : 0 }"></span>
                    </template>
                </div>
            </div>

            <div class="minimap">
                <DendroMinimap :nav="nav" :version="version" :size="minimap" @changed="version++" />
            </div>
            <div v-if="rubber" class="rubber" :class="{ remove: rubber.remove }"
                :style="{ left: rubber.left + 'px', top: rubber.top + 'px', width: rubber.width + 'px', height: rubber.height + 'px' }"></div>
        </div>
    </div>
</template>

<style scoped>
.dendro-grid {
    position: relative;
    overflow: hidden;
    background: var(--bg-secondary);
    color: var(--text-primary);
    user-select: none;
    touch-action: none;
    outline: none;
}

.layer {
    position: absolute;
    inset: 0;
}

.layer.zoomIn { animation: zoomIn .22s ease-out; }
.layer.zoomOut { animation: zoomOut .22s ease-out; }
@keyframes zoomIn { from { transform: scale(.55); opacity: .2; } to { transform: none; opacity: 1; } }
@keyframes zoomOut { from { transform: scale(1.6); opacity: .2; } to { transform: none; opacity: 1; } }

.cell { position: absolute; background: var(--bg-tertiary); cursor: pointer; }
.cell.off { background: transparent; cursor: default; }
.cell img { width: 100%; height: 100%; object-fit: contain; display: block; }
.cell.cover img { object-fit: cover; }
.cell.center { outline: 3px solid var(--primary); outline-offset: 1px; box-shadow: 0 0 0 5px rgba(255, 255, 255, .7), 0 0 24px 6px rgba(22, 120, 194, .35); z-index: 1; }
/* a group of several images: stacked-card edge + count */
.cell.group { box-shadow: 3px 3px 0 var(--border-dark), 6px 6px 0 var(--border-color); }
.cell.center.group { box-shadow: 0 0 0 5px rgba(255, 255, 255, .7), 0 0 24px 6px rgba(22, 120, 194, .35); }
.cell .count { position: absolute; right: 4px; bottom: 4px; padding: 0 5px; border-radius: 3px; background: rgba(0, 0, 0, .72); color: #fff; font-size: 11px; line-height: 16px; }
.nocount .cell .count { display: none; }
/* flat plane: lines between the groups of the map, in the middle of the gap */
.cell .edge { position: absolute; inset: calc(var(--gap, 0px) / -2); pointer-events: none; border: 0 solid var(--text-secondary); z-index: 2; }
.cell .edge.l { border-left-width: 2px; }
.cell .edge.r { border-right-width: 2px; }
.cell .edge.t { border-top-width: 2px; }
.cell .edge.b { border-bottom-width: 2px; }
/* selection: all of a group (tint + frame) or part of it (bar = the share selected) */
.cell .pick { position: absolute; inset: 0; pointer-events: none; z-index: 1; }
.cell .pick.all { background: rgba(70, 160, 255, .28); box-shadow: inset 0 0 0 4px #4aa3ff; }
.cell .pick.some { box-shadow: inset 0 0 0 2px rgba(74, 163, 255, .7); }
.cell .pick.some::after { content: ''; position: absolute; left: 0; bottom: 0; height: 5px; width: calc(var(--f) * 100%); background: #4aa3ff; }

.rubber { position: absolute; z-index: 6; pointer-events: none; border: 1.5px solid #4aa3ff; background: rgba(74, 163, 255, .15); }
.rubber.remove { border-color: #ff6a5a; background: rgba(255, 106, 90, .15); }

.dendro-grid { display: flex; flex-direction: column; }
.header {
    flex: 0 0 40px;
    height: 40px;
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 0 10px;
    border-bottom: 1px solid var(--border-color);
    background: var(--bg-primary);
    font-size: 12px;
    overflow: hidden;
}
.crumbs { flex: 0 1 auto; min-width: 0; overflow: hidden; }
.hud { margin-left: auto; white-space: nowrap; color: var(--text-primary); }
.help-icon { color: var(--text-secondary); font-size: 15px; cursor: help; }
.area { position: relative; flex: 1 1 auto; min-height: 0; overflow: hidden; }
.minimap { position: absolute; left: 10px; top: 10px; z-index: 4; }
</style>
