<!-- The overview of the current map (or of the flat plane): one coloured square per group, the screen frame and the centre. A click moves there. -->
<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { DendroNav } from './dendroNav'
import { DendroMap, nodeColor } from './dendroMap'
import { FlatPlane } from './dendroFlat'
import { size as nodeSize } from './dendroTree'

const props = defineProps<{
    nav: DendroNav
    version: number
    /** Longest side in px; 0 hides the minimap. */
    size: number
}>()

const emit = defineEmits<{ (e: 'changed'): void }>()

const PAD = 4
const canvas = ref<HTMLCanvasElement | null>(null)
// px per map (or flat) cell of the last drawing
let scale = 1

// no minimap when the screen is the whole map
const visible = computed(() => {
    props.version
    return props.size > 0 && (!!props.nav.flat || !props.nav.fixed())
})

// one pixel per image, coloured by its group; built once per flat plane
const flatPics = new WeakMap<FlatPlane, HTMLCanvasElement>()
function flatPic(f: FlatPlane, mp: DendroMap): HTMLCanvasElement {
    let pic = flatPics.get(f)
    if (pic) return pic
    pic = document.createElement('canvas')
    pic.width = f.cols; pic.height = f.rows
    const ctx = pic.getContext('2d')!
    const im = ctx.createImageData(f.cols, f.rows)
    const colors = mp.groups.map(g => nodeColor(props.nav.tree, g))
    for (let c = 0; c < f.grp.length; c++) {
        const gi = f.grp[c]
        if (gi < 0) continue
        const [r, g, b] = colors[gi]
        im.data[c * 4] = r; im.data[c * 4 + 1] = g; im.data[c * 4 + 2] = b; im.data[c * 4 + 3] = 255
    }
    ctx.putImageData(im, 0, 0)
    flatPics.set(f, pic)
    return pic
}

function setup(cols: number, rows: number): { ctx: CanvasRenderingContext2D; k: number; w: number; h: number } {
    const el = canvas.value!
    const k = scale = props.size / Math.max(cols, rows), w = cols * k, h = rows * k, dpr = devicePixelRatio || 1
    if (el.width !== Math.round(w * dpr) || el.height !== Math.round(h * dpr)) {
        el.width = Math.round(w * dpr); el.height = Math.round(h * dpr)
        el.style.width = `${w}px`; el.style.height = `${h}px`
    }
    const ctx = el.getContext('2d')!
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, w, h)
    return { ctx, k, w, h }
}

function drawMap(mp: DendroMap) {
    const t = props.nav.tree, { ctx, k } = setup(mp.cols, mp.rows)
    // bigger groups brighter
    const big = Math.log(Math.max(...mp.groups.map(g => nodeSize(t, g))) + 1) || 1
    for (let i = 0; i < mp.grid.length; i++) {
        const g = mp.grid[i]
        if (g < 0) continue
        const x = i % mp.cols, y = Math.floor(i / mp.cols)
        ctx.globalAlpha = 0.35 + 0.65 * Math.log(nodeSize(t, g) + 1) / big
        ctx.fillStyle = `rgb(${nodeColor(t, g).join(',')})`
        ctx.fillRect(x * k, y * k, Math.max(1, k - 0.5), Math.max(1, k - 0.5))
    }
    ctx.globalAlpha = 1
    const { cam, screen: s } = props.nav
    ctx.strokeStyle = '#fff'; ctx.lineWidth = 1.5
    if (!mp.wrap) ctx.strokeRect((cam[0] - s.hx) * k, (cam[1] - s.hy) * k, s.W * k, s.H * k) // a wrapped map is the whole screen
    ctx.fillStyle = '#fff'; ctx.beginPath(); ctx.arc((cam[0] + 0.5) * k, (cam[1] + 0.5) * k, Math.max(2.5, k * 0.3), 0, 7); ctx.fill()
}

function drawFlat(f: FlatPlane) {
    const { ctx, k, w, h } = setup(f.cols, f.rows)
    ctx.imageSmoothingEnabled = k < 1
    ctx.drawImage(flatPic(f, props.nav.here()), 0, 0, w, h)
    const { cam, screen: s } = props.nav
    ctx.strokeStyle = '#fff'; ctx.lineWidth = 1.5
    ctx.strokeRect((cam[0] - s.hx) * k, (cam[1] - s.hy) * k, s.W * k, s.H * k)
    ctx.fillStyle = '#fff'; ctx.beginPath(); ctx.arc((cam[0] + 0.5) * k, (cam[1] + 0.5) * k, 3, 0, 7); ctx.fill()
}

function draw() {
    if (!visible.value || !canvas.value) return
    if (props.nav.flat) drawFlat(props.nav.flat)
    else drawMap(props.nav.here())
}

function onDown(e: PointerEvent) {
    const r = canvas.value!.getBoundingClientRect()
    const x = Math.floor((e.clientX - r.left - PAD) / scale), y = Math.floor((e.clientY - r.top - PAD) / scale)
    const nav = props.nav
    if (nav.flat ? nav.flatMove(x, y) : nav.moveTo(x, y)) emit('changed')
}

onMounted(draw)
watch(() => [props.version, props.size, props.nav, visible.value], draw, { flush: 'post' })
</script>

<template>
    <canvas v-show="visible" ref="canvas" class="dendro-minimap" @pointerdown.stop="onDown" />
</template>

<style scoped>
.dendro-minimap {
    display: block;
    padding: 4px;
    box-sizing: content-box;
    background: rgba(0, 0, 0, 0.55);
    border-radius: 4px;
    cursor: crosshair;
}
</style>
