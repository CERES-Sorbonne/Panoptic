<!-- The cluster map: draws nav.cells() and forwards pointer, wheel and key input to DendroNav.
     All data comes in props (no stores), so a scratch harness can mount it. -->
<script setup lang="ts">
import { computed, markRaw, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import NumText from '@/components/utils/NumText.vue'
import wTT from '@/components/tooltips/withToolTip.vue'
import DendroCrumbs from './DendroCrumbs.vue'
import DendroMinimap from './DendroMinimap.vue'
import DendroFlatCanvas from './DendroFlatCanvas.vue'
import type { FlatTile } from './dendroFlat'
import { DendroNav, NavPrefs, NavSelection } from './dendroNav'
import { DendroTree, size } from './dendroTree'
import { growPick } from './dendroConcept'
import { cellAt as gridCellAt, cellRect } from './dendroScreen'
import { boxLayout, boxAt, boxCellAt, BoxLayout } from './dendroBoxes'
import { preload } from './thumbCache'
import { flatAt } from './dendroFlat'

const props = defineProps<{
    tree: DendroTree
    prefs: NavPrefs
    cover: boolean
    showCount: boolean
    /** Cluster boxes: how many clusters get a frame; 0 = plain grid. */
    boxes?: number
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
    /** Space held over a cell: zoom on its image (the group's representative); -1 closes. */
    (e: 'zoom', leaf: number): void
    /** V: show the images most like this one (the highlighted image). */
    (e: 'similar', leaf: number): void
    /** The flat plane images big enough for an overlay (the flat-tile slot draws on them). */
    (e: 'tiles', tiles: FlatTile[]): void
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
const flatTiles = shallowRef<FlatTile[]>([])
watch(isFlat, v => { if (!v && flatTiles.value.length) { flatTiles.value = []; emits('tiles', []) } })
const helpKey = computed(() => (hud.value.similar ? 'main.dendro.help_similar' : isFlat.value ? 'main.dendro.help_flat' : mouseMode.value ? 'main.dendro.help_mouse' : 'main.dendro.help_keys'))
watch(isFlat, v => emits('flat', v))
// a held zoom follows the view (the flat canvas moves the hovered image)
watch(version, () => { if (zooming) zoomHovered() })

const dpr = () => window.devicePixelRatio || 1
const thumbPx = computed(() => 2 ** Math.ceil(Math.log2(Math.max(128, screen.value.cs * dpr()))))

// nested cluster boxes (not on the flat plane): where each cell goes, and the frames
const layout = computed<BoxLayout | null>(() => {
    if (!props.boxes || isFlat.value) return null
    const n = nav.value, b = box()
    return boxLayout(props.tree, n.roots(), n.mapGroups(), cells.value, b.width, b.height, props.prefs.gap, props.boxes, n.splitKey())
})
const HIDDEN = { left: '-9999px', top: '-9999px', width: '0px', height: '0px' }
const rects = computed(() => {
    const s = screen.value, l = layout.value
    if (l) return cells.value.map(c => {
        const r = l.cells.get(c.i)
        return r ? { left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px' } : HIDDEN
    })
    return cells.value.map(c => {
        const r = cellRect(s, c.i)
        return { left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px' }
    })
})

// keep the next move's thumbnails decoded
let preloadTimer = 0
watch(version, () => {
    clearTimeout(preloadTimer)
    preloadTimer = window.setTimeout(() => {
        if (nav.value.flat) return
        const px = thumbPx.value
        preload(nav.value.preloadLeaves().map(l => props.thumbUrl(l, px)))
    }, 0)
}, { immediate: true })

function offset(c: { i: number }): [number, number] {
    const s = screen.value
    return [(c.i % s.W) - s.hx, Math.floor(c.i / s.W) - s.hy]
}
// the screen cell under a point (centre offset), on the grid or inside the boxes
function cellAt(x: number, y: number): [number, number] | null {
    const l = layout.value
    if (!l) return gridCellAt(nav.value.screen, x, y)
    const i = boxCellAt(l, props.prefs.gap, x, y)
    return i < 0 ? null : offset({ i })
}

// the box under the pointer looks hovered, over its images too (not with cmd / ctrl: then the image is the target)
const ptr = ref<{ x: number; y: number; mod: boolean } | null>(null)
const hotBox = computed(() => {
    const l = layout.value, p = ptr.value
    return l && p && !p.mod ? boxAt(l, nav.value.roots(), p.x, p.y) : -1
})
function onModKey(e: KeyboardEvent) {
    if (ptr.value && (e.key === 'Meta' || e.key === 'Control')) ptr.value = { ...ptr.value, mod: e.type === 'keydown' }
}
// zoom into the innermost box under a point: its cluster becomes the next map
function openBoxAt(x: number, y: number): boolean {
    const l = layout.value
    const b = l ? l.boxes[boxAt(l, nav.value.roots(), x, y)] : undefined
    return !!b && nav.value.openNode(b.node)
}
function onLayerClick(e: MouseEvent) {
    if (!mouseMode.value && !(e.target as HTMLElement).closest('.cell')) run(openBoxAt(...local(e)))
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
    const [x, y] = local(e)
    ptr.value = { x, y, mod: e.metaKey || e.ctrlKey }
    if (zooming) zoomHovered()
    if (!nav.value.mouseMode()) return
    if (!drag) {
        const c = cellAt(x, y)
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
    if (!d.moved) { // click: toggle the group under the pointer (or zoom into the box under it)
        const c = cellAt(x, y)
        if (!c) { run(openBoxAt(x, y)); return }
        const g = n.groupAt(n.cam[0] + c[0], n.cam[1] + c[1])
        const cell = cells.value.find(v => v.node === g)
        if (g >= 0 && cell) setPicked([g], cell.picked < cell.size)
        return
    }
    // every cell the rectangle touches
    const l = layout.value
    if (l) {
        const x0 = Math.min(d.x, x), x1 = Math.max(d.x, x), y0 = Math.min(d.y, y), y1 = Math.max(d.y, y), hit: number[] = []
        for (const c of cells.value) {
            const r = l.cells.get(c.i)
            if (r && c.node >= 0 && r.left < x1 && r.left + r.width > x0 && r.top < y1 && r.top + r.height > y0) hit.push(c.node)
        }
        setPicked([...new Set(hit)], !d.remove)
        return
    }
    const a = gridCellAt(s, Math.max(Math.min(d.x, x), s.offX), Math.max(Math.min(d.y, y), s.offY))
    const b = gridCellAt(s, Math.min(Math.max(d.x, x), s.offX + s.W * s.cw - 1), Math.min(Math.max(d.y, y), s.offY + s.H * s.ch - 1))
    if (!a || !b) return
    setPicked(n.groupsInScreenRect(a, b), !d.remove)
}

function onPointerCancel() { drag = null; rubber.value = null }
function onPointerLeave() { ptr.value = null; if (zooming) zoomHovered() }

function onPointerEnter() {
    const t = document.activeElement
    if (t && ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName)) return
    root.value?.focus({ preventScroll: true })
}

// one step per wheel gesture: trackpads send many small events, followed by momentum events
// that can outlast a fixed cooldown. So after a step, wait until the wheel stream has been
// quiet for this long before accepting another one.
const WHEEL_STEP = 40, WHEEL_QUIET_MS = 200
let wheelSum = 0, wheelOpp = 0, wheelDir = 0, wheelReady = true, wheelTimer = 0
function onWheel(e: WheelEvent) {
    const n = nav.value
    if (!n.mouseMode()) return
    e.preventDefault()
    clearTimeout(wheelTimer)
    wheelTimer = window.setTimeout(() => { wheelReady = true; wheelSum = 0; wheelOpp = 0 }, WHEEL_QUIET_MS)
    const dir = Math.sign(e.deltaY)
    let delta: number
    if (!wheelReady) {
        // reversing during the quiet tail is a new gesture (e.g. zooming straight back out)
        if (!dir || dir === wheelDir) { wheelOpp = 0; return }
        wheelOpp += e.deltaY
        if (Math.abs(wheelOpp) < WHEEL_STEP) return
        delta = wheelOpp
    } else {
        wheelSum += e.deltaY
        if (Math.abs(wheelSum) < WHEEL_STEP) return
        delta = wheelSum
    }
    const [x, y] = local(e)
    const c = cellAt(x, y)
    let changed = c ? n.hover(c[0], c[1]) : false
    // in: the selection when there is one, else the hovered image's group with cmd / ctrl,
    // else the innermost cluster box under the pointer (the hovered group when no box holds it)
    if (delta >= 0) changed = n.back() || changed
    else if (props.selection.picked(props.tree.root) > 0 || e.metaKey || e.ctrlKey || !openBoxAt(x, y)) changed = n.deeper() || changed
    else changed = true
    run(changed)
    wheelDir = dir
    wheelSum = 0
    wheelOpp = 0
    wheelReady = false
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
    v: () => { const l = nav.value.hiLeaf(); if (l >= 0) emits('similar', l); return false },
}
// the image of the cell under the pointer, else of the highlighted cell
let zooming = false
function zoomHovered() {
    const n = nav.value, p = ptr.value
    if (n.flat) { emits('zoom', flatAt(n.flat, n.cam[0], n.cam[1])); return } // the hovered image is the camera cell
    const c = p ? cellAt(p.x, p.y) : null
    const g = c ? n.groupAt(n.cam[0] + c[0], n.cam[1] + c[1]) : n.hiGroup()
    const cell = g >= 0 ? cells.value.find(v => v.node === g) : undefined
    emits('zoom', cell ? cell.leaf : -1)
}
function stopZoom() {
    if (!zooming) return
    zooming = false
    emits('zoom', -1)
}
const held = new Map<string, number>()
const keyName = (e: KeyboardEvent) => (e.key.length === 1 ? e.key.toLowerCase() : e.key)

function onKeyDown(e: KeyboardEvent) {
    if (e.metaKey || e.ctrlKey || e.altKey) return
    const k = keyName(e)
    if (k === ' ') { e.preventDefault(); if (!e.repeat) { zooming = true; zoomHovered() } return }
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
    if (k === ' ') stopZoom()
    clearInterval(held.get(k))
    held.delete(k)
}
function stopKeys() {
    stopZoom()
    for (const t of held.values()) clearInterval(t)
    held.clear()
}

onMounted(() => {
    root.value?.addEventListener('wheel', onWheel, { passive: false })
    window.addEventListener('keydown', onModKey)
    window.addEventListener('keyup', onModKey)
})
onBeforeUnmount(() => {
    root.value?.removeEventListener('wheel', onWheel)
    window.removeEventListener('keydown', onModKey)
    window.removeEventListener('keyup', onModKey)
    stopKeys()
    clearTimeout(preloadTimer)
    clearTimeout(wheelTimer)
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
function showSimilar(ranked: number[]) { run(nav.value.showSimilar(ranked)) }
function hiLeaf() { return nav.value.hiLeaf() }
function isSimilar() { return !!nav.value.flat?.similar }
defineExpose({ toggleFlat, goTop, grow, showSimilar, hiLeaf, isSimilar })
</script>

<template>
    <div ref="root" class="dendro-grid" tabindex="0" :style="{ width: width + 'px', height: height + 'px', '--gap': prefs.gap + 'px' }"
        :class="{ nocount: !showCount, mouse: mouseMode, boxhot: hotBox >= 0 }"
        @pointerdown="onPointerDown" @pointermove="onPointerMove" @pointerup="onPointerUp"
        @pointercancel="onPointerCancel" @pointerenter="onPointerEnter" @pointerleave="onPointerLeave" @dragstart.prevent
        @keydown="onKeyDown" @keyup="onKeyUp" @blur="stopKeys">
        <div class="header" @pointerdown.stop>
            <div class="crumbs">
                <DendroCrumbs :nav="nav" :version="version" :thumb-url="thumbUrl" @changed="version++" />
            </div>
            <div class="hud">
                <NumText keypath="main.dendro.hud_level" :values="{ level: hud.level }" />
                <template v-if="hud.flat">
                    · <NumText :keypath="hud.similar ? 'main.dendro.hud_similar' : 'main.dendro.hud_flat'" :values="{ count: hud.flatCount.toLocaleString() }" />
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
        <div ref="area" class="area" @pointerleave="ptr = null">
            <DendroFlatCanvas v-if="isFlat" :nav="nav" :version="version" :width="box().width" :height="box().height"
                :cover="cover" :gap="prefs.gap" :cell-size="prefs.cellSize" :thumb-url="thumbUrl" :selection="selection" @changed="version++"
                @tiles="t => { flatTiles = t; emits('tiles', t) }" />
            <!-- over the flat plane: what the parent draws on each big enough image (properties) -->
            <div v-if="isFlat && flatTiles.length" class="flat-tiles">
                <template v-for="t in flatTiles" :key="t.leaf"><slot name="flat-tile" :tile="t" /></template>
            </div>
            <div v-if="!isFlat" ref="layer" class="layer" @click="onLayerClick">
                <template v-if="layout">
                    <div v-for="(b, k) in layout.boxes" :key="b.node" class="box" :class="{ hot: k === hotBox }"
                        :style="{ left: b.left + 'px', top: b.top + 'px', width: b.width + 'px', height: b.height + 'px' }">
                        <span v-if="b.label"><b class="num">{{ b.size.toLocaleString() }}</b> {{ $t('main.dendro.box_images') }}</span>
                    </div>
                </template>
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

            <div v-if="!isFlat" class="minimap">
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
/* a group of several images: its count */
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

/* nested cluster boxes: a frame per split, labelled with its image count; the hovered one is the target */
.box { position: absolute; box-sizing: border-box; border: 1px solid var(--border-color); background: rgba(0, 0, 0, .025); border-radius: 3px; }
.box.hot { border-color: var(--primary); background: rgba(22, 120, 194, .07); box-shadow: inset 0 0 0 1px var(--primary); }
.box span { position: absolute; left: 5px; top: 1px; font-size: 10px; line-height: 13px; color: var(--text-secondary); white-space: nowrap; pointer-events: none; }
.box span b { font-weight: 600; color: var(--text-primary); }
.box.hot > span, .box.hot > span b { color: var(--primary); }
.boxhot .cell.center { outline: none; box-shadow: none; }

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
.flat-tiles { position: absolute; left: 0; top: 0; width: 0; height: 0; pointer-events: none; z-index: 2; }
</style>
