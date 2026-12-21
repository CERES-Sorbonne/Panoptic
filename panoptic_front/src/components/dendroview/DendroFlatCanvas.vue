<!-- The flat plane on one canvas: drag to pan, wheel / pinch to zoom about the pointer, hover highlights,
     click selects / unselects an image, double-click goes into its group. -->
<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { DendroNav, NavSelection } from './dendroNav'
import { FlatPlane, FlatTile, flatAt, flatGroup } from './dendroFlat'

const props = defineProps<{
    nav: DendroNav
    version: number
    width: number
    height: number
    cover: boolean
    gap: number
    cellSize: number
    thumbUrl: (leaf: number, px: number) => string
    selection: NavSelection & { set(nodes: number[], on: boolean): void }
}>()
const emits = defineEmits<{
    (e: 'changed'): void
    /** The images drawn big enough to carry an overlay (screen px, relative to the canvas). */
    (e: 'tiles', tiles: FlatTile[]): void
}>()
// overlays only on cells at least this big, and at most this many of them
const TILE_MIN = 60, TILE_MAX = 400

const canvas = ref<HTMLCanvasElement | null>(null)
// cell size (px), and the plane point (in cells) at the centre of the view
let fz = 1, fx = 0, fy = 0
let plane: FlatPlane | null = null
let overview: HTMLCanvasElement | null = null

const minZoom = (f: FlatPlane) => 0.8 * Math.min(props.width / f.cols, props.height / f.rows)
const maxZoom = () => Math.max(props.width, props.height)

// far away: one pixel per image, coloured by its group
function makeOverview(f: FlatPlane): HTMLCanvasElement {
    const c = document.createElement('canvas')
    c.width = f.cols; c.height = f.rows
    const ctx = c.getContext('2d')!, img = ctx.createImageData(f.cols, f.rows)
    for (let i = 0; i < f.grp.length; i++) {
        const g = f.grp[i]
        if (g < 0) continue
        const h = (g * 137.508) % 360, [r, gg, b] = hsl(h, 0.35, 0.55)
        img.data[i * 4] = r; img.data[i * 4 + 1] = gg; img.data[i * 4 + 2] = b; img.data[i * 4 + 3] = 255
    }
    ctx.putImageData(img, 0, 0)
    return c
}
function hsl(h: number, s: number, l: number): [number, number, number] {
    const k = (n: number) => (n + h / 30) % 12, a = s * Math.min(l, 1 - l)
    const f = (n: number) => l - a * Math.max(-1, Math.min(k(n) - 3, 9 - k(n), 1))
    return [f(0) * 255, f(8) * 255, f(4) * 255]
}

// thumbnails, most recently drawn last
const tex = new Map<string, HTMLImageElement>()
function texOf(id: number, px: number): HTMLImageElement | null {
    const url = props.thumbUrl(id, px)
    let im = tex.get(url)
    if (im) { tex.delete(url); tex.set(url, im) }
    else {
        im = new Image(); im.decoding = 'async'; im.onload = schedule; im.src = url; tex.set(url, im)
        while (tex.size > 6000) tex.delete(tex.keys().next().value as string)
    }
    return im.complete && im.naturalWidth ? im : null
}

const css = (name: string) => getComputedStyle(canvas.value!).getPropertyValue(name).trim()
let raf = 0
function schedule() { if (!raf) raf = requestAnimationFrame(() => { raf = 0; render() }) }

function render() {
    const cv = canvas.value, f = plane
    if (!cv || !f) return
    const w = props.width, h = props.height, dpr = window.devicePixelRatio || 1
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
        cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr)
    }
    const c = cv.getContext('2d')!, bg = css('--bg-primary') || '#fff'
    c.setTransform(dpr, 0, 0, dpr, 0, 0)
    c.fillStyle = bg; c.fillRect(0, 0, w, h)
    const x0 = fx - w / 2 / fz, y0 = fy - h / 2 / fz
    const sx = (X: number) => (X - x0) * fz, sy = (Y: number) => (Y - y0) * fz
    c.imageSmoothingEnabled = false
    c.drawImage(overview!, sx(0), sy(0), f.cols * fz, f.rows * fz)
    const a0 = Math.max(0, Math.floor(x0)), a1 = Math.min(f.cols - 1, Math.floor(x0 + w / fz))
    const b0 = Math.max(0, Math.floor(y0)), b1 = Math.min(f.rows - 1, Math.floor(y0 + h / fz))
    const near = fz >= 12 && (a1 - a0 + 1) * (b1 - b0 + 1) < 8000
    const gap = fz >= 30 ? Math.min(props.gap, fz * 0.06) : 0, inner = fz - gap
    const px = 2 ** Math.ceil(Math.log2(Math.max(64, Math.min(512, fz * dpr))))
    c.imageSmoothingEnabled = true
    if (near) {
        for (let y = b0; y <= b1; y++) for (let x = a0; x <= a1; x++) {
            const id = f.img[y * f.cols + x]
            if (id < 0) continue
            const im = texOf(id, px)
            if (!im) continue // still loading: its group colour shows
            const X = sx(x) + gap / 2, Y = sy(y) + gap / 2
            c.fillStyle = bg; c.fillRect(sx(x), sy(y), fz, fz)
            const iw = im.naturalWidth, ih = im.naturalHeight
            if (props.cover) { const q = Math.min(iw, ih); c.drawImage(im, (iw - q) / 2, (ih - q) / 2, q, q, X, Y, inner, inner) }
            else { const r = Math.min(inner / iw, inner / ih); c.drawImage(im, X + (inner - iw * r) / 2, Y + (inner - ih * r) / 2, iw * r, ih * r) }
        }
        // lines between the groups of the map
        c.strokeStyle = css('--text-secondary') || '#888'; c.lineWidth = 2; c.beginPath()
        for (let y = b0; y <= b1; y++) for (let x = a0; x <= a1; x++) {
            const g = flatGroup(f, x, y)
            if (g < 0) continue
            if (flatGroup(f, x + 1, y) !== g) { c.moveTo(sx(x + 1), sy(y)); c.lineTo(sx(x + 1), sy(y + 1)) }
            if (flatGroup(f, x, y + 1) !== g) { c.moveTo(sx(x), sy(y + 1)); c.lineTo(sx(x + 1), sy(y + 1)) }
            if (x === 0 || flatGroup(f, x - 1, y) < 0) { c.moveTo(sx(x), sy(y)); c.lineTo(sx(x), sy(y + 1)) }
            if (y === 0 || flatGroup(f, x, y - 1) < 0) { c.moveTo(sx(x), sy(y)); c.lineTo(sx(x + 1), sy(y)) }
        }
        c.stroke()
    }
    // selected images
    if (props.selection.picked(props.nav.tree.root) > 0) {
        c.fillStyle = 'rgba(70, 160, 255, .28)'; c.strokeStyle = '#4aa3ff'; c.lineWidth = 2
        for (let y = b0; y <= b1; y++) for (let x = a0; x <= a1; x++) {
            const id = f.img[y * f.cols + x]
            if (id < 0 || !props.selection.picked(id)) continue
            c.fillRect(sx(x), sy(y), fz, fz)
            if (fz >= 12) c.strokeRect(sx(x) + gap / 2 + 1, sy(y) + gap / 2 + 1, inner - 2, inner - 2)
        }
    }
    // the cells big enough for an overlay
    const tiles: FlatTile[] = []
    if (inner >= TILE_MIN && (a1 - a0 + 1) * (b1 - b0 + 1) <= TILE_MAX)
        for (let y = b0; y <= b1; y++) for (let x = a0; x <= a1; x++) {
            const id = f.img[y * f.cols + x]
            if (id >= 0) tiles.push({ leaf: id, x: sx(x) + gap / 2, y: sy(y) + gap / 2, size: inner })
        }
    sendTiles(tiles)
    // the highlighted image
    const [cx, cy] = props.nav.cam
    if (flatAt(f, cx, cy) >= 0) {
        c.strokeStyle = css('--primary') || '#1678c2'; c.lineWidth = 3
        c.strokeRect(sx(cx) - 2, sy(cy) - 2, fz + 4, fz + 4)
    }
}

let lastTiles = ''
function sendTiles(tiles: FlatTile[]) {
    const key = tiles.map(t => `${t.leaf},${Math.round(t.x)},${Math.round(t.y)},${Math.round(t.size)}`).join(';')
    if (key === lastTiles) return
    lastTiles = key
    emits('tiles', tiles)
}

// a new plane: start at the cell size, centred on the highlighted image
function enter(f: FlatPlane) {
    plane = f
    overview = makeOverview(f)
    fz = Math.max(minZoom(f), Math.min(props.cellSize, maxZoom()))
    fx = props.nav.cam[0] + 0.5; fy = props.nav.cam[1] + 0.5
}
// keep the highlight in view when keys move it
function follow() {
    const [cx, cy] = props.nav.cam, hw = props.width / 2 / fz, hh = props.height / 2 / fz
    if (cx < fx - hw || cx + 1 > fx + hw || cy < fy - hh || cy + 1 > fy + hh) { fx = cx + 0.5; fy = cy + 0.5 }
}
let lastCam = ''
let hovering = false // the last cam change came from the pointer: do not re-centre
watch(() => [props.version, props.nav.flat], () => {
    const f = props.nav.flat
    if (!f) { plane = null; sendTiles([]); return }
    if (f !== plane) enter(f)
    const key = props.nav.cam.join(',')
    if (key !== lastCam && !hovering) follow()
    lastCam = key
    hovering = false
    schedule()
}, { immediate: true })
watch(() => [props.width, props.height, props.cover, props.gap], schedule)

// ---------- input ----------
const cellOf = (e: MouseEvent): [number, number] => {
    const r = canvas.value!.getBoundingClientRect()
    return [Math.floor(fx + (e.clientX - r.left - r.width / 2) / fz), Math.floor(fy + (e.clientY - r.top - r.height / 2) / fz)]
}
let drag: { x: number; y: number; fx: number; fy: number; moved: boolean } | null = null
const grabbing = ref(false)

function onDown(e: PointerEvent) {
    if (e.button !== 0) return
    e.preventDefault()
    canvas.value?.setPointerCapture(e.pointerId)
    drag = { x: e.clientX, y: e.clientY, fx, fy, moved: false }
}
function onMove(e: PointerEvent) {
    if (drag) {
        if (!drag.moved && Math.hypot(e.clientX - drag.x, e.clientY - drag.y) < 4) return
        drag.moved = true; grabbing.value = true
        fx = drag.fx - (e.clientX - drag.x) / fz; fy = drag.fy - (e.clientY - drag.y) / fz
        schedule()
        return
    }
    const [x, y] = cellOf(e), f = plane
    if (!f || flatAt(f, x, y) < 0) return
    if (props.nav.flatMove(x, y)) { hovering = true; emits('changed') }
}
function onUp(e: PointerEvent) {
    const d = drag
    drag = null; grabbing.value = false
    if (!d || d.moved || !plane) return
    const [x, y] = cellOf(e), id = flatAt(plane, x, y)
    if (id < 0) return
    props.selection.set([id], !props.selection.picked(id))
    emits('changed')
}
function onCancel() { drag = null; grabbing.value = false }
function onDbl(e: MouseEvent) {
    const [x, y] = cellOf(e)
    if (!plane || flatAt(plane, x, y) < 0) return
    props.nav.flatMove(x, y)
    props.nav.leaveFlat(true)
    emits('changed')
}
function onWheel(e: WheelEvent) {
    e.preventDefault()
    e.stopPropagation()
    if (!plane) return
    const r = canvas.value!.getBoundingClientRect(), mx = e.clientX - r.left - r.width / 2, my = e.clientY - r.top - r.height / 2
    const wx = fx + mx / fz, wy = fy + my / fz // the plane point under the pointer stays under it
    const k = e.ctrlKey ? 0.01 : 0.0015 // pinch on a trackpad comes as ctrl + wheel
    fz = Math.max(minZoom(plane), Math.min(maxZoom(), fz * Math.exp(-e.deltaY * k)))
    fx = wx - mx / fz; fy = wy - my / fz
    schedule()
}

onMounted(() => canvas.value?.addEventListener('wheel', onWheel, { passive: false }))
onBeforeUnmount(() => {
    canvas.value?.removeEventListener('wheel', onWheel)
    cancelAnimationFrame(raf)
    tex.clear()
})
</script>

<template>
    <canvas ref="canvas" class="flat-canvas" :class="{ grabbing }"
        :style="{ width: width + 'px', height: height + 'px' }"
        @pointerdown.stop="onDown" @pointermove.stop="onMove" @pointerup.stop="onUp" @pointercancel="onCancel"
        @dblclick="onDbl" @dragstart.prevent />
</template>

<style scoped>
.flat-canvas { position: absolute; left: 0; top: 0; display: block; cursor: default; touch-action: none; }
.flat-canvas.grabbing { cursor: grabbing; }
</style>
