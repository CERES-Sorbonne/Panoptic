<script lang="ts">
// Module-level cache of URLs that have already loaded at least once (and are therefore in
// the browser's HTTP cache). Lets a freshly-mounted/recycled cell show the image instantly
// instead of blanking while it reloads — the main source of flicker during live updates.
const loadedUrlCache = new Set<string>()
</script>

<script setup lang="ts">
import { useRowEntryStore } from '@/data/composables/useRows'
import { SERVER_PREFIX } from '@/data/api/panopticApi'
import { usePanopticStore } from '@/data/stores/panopticStore'
import { useDataStore } from '@/data/stores/dataStore'
import { computed, ref, watch, onUnmounted } from 'vue'

const props = defineProps<{
    instanceId:  number
    width:       number
    height:      number
    noClick?:    boolean
    border?:     number
    isZoom?:     boolean
    // Fill the whole box instead of fitting inside it: the image is scaled up until it covers
    // width AND height, and the overflow is cropped (centred, so it crops evenly on both sides).
    cover?:      boolean
    // Another image of the instance (one of its files, by content id) instead of its cover. Its
    // size is read from the loaded image.
    contentId?:  number
}>()

const panoptic   = usePanopticStore()
const data       = useDataStore()
const instanceStore = useRowEntryStore()
const loadedUrl  = ref<string | null>(null)
const activeUrl  = ref('')
let loadTimer: ReturnType<typeof setTimeout> | null = null

const entryContent = computed(() => instanceStore.instanceData[props.instanceId]?.contentId ?? undefined)
const contentId = computed(() => props.contentId ?? entryContent.value)
// The entry's size is its cover's: another image of the instance has its own.
const ownImage = computed(() => props.contentId === undefined || props.contentId === entryContent.value)
const imageWidth  = computed(() => ownImage.value
    ? instanceStore.instanceData[props.instanceId]?.width as number | undefined
    : natural.value?.w)
const imageHeight = computed(() => ownImage.value
    ? instanceStore.instanceData[props.instanceId]?.height as number | undefined
    : natural.value?.h)
// Subimage rows: the rectangle of the file image shown, fractions of its EXIF-rotated frame
// (the frame the thumbnails are stored in).
const crop = computed(() => instanceStore.instanceData[props.instanceId]?.crop)
// Pixel size of the loaded image, for the crop's aspect ratio (a subimage entry has no size).
const natural = ref<{ w: number, h: number } | null>(null)

// Size asked from the server, rounded up to a power of two. The server only stores a few
// sizes (128/256/1024...), so this picks the same one, and gives an image the same URL in
// cells a pixel apart (browser cache hits).
const requestSize = computed(() => {
    const c = crop.value
    // A crop shows a part of the image: ask the whole image at the size that part needs, so a
    // small crop gets a large thumbnail or the original (by_size serves it past the largest).
    const px = c
        ? Math.min(4096, Math.max((props.width || 0) / Math.max(c.x1 - c.x0, 1e-3), (props.height || 0) / Math.max(c.y1 - c.y0, 1e-3), 128))
        : Math.max(props.width || 0, props.height || 0, 128)
    return 2 ** Math.ceil(Math.log2(px))
})

function buildUrl(s: number, size: number): string {
    const projectId = panoptic.connectionState?.connectedProject
    return `${SERVER_PREFIX}/projects/${projectId}/image/by_size/${s}?size=${size}`
}

// The image shown (or loading) and the size it was asked at.
let shownContent: number | undefined
let shownSize = 0

watch([contentId, requestSize], ([s, size]) => {
    if (s == null) {
        // No image for this instance → clear.
        if (loadTimer) clearTimeout(loadTimer)
        activeUrl.value = ''
        loadedUrl.value = null
        shownContent = undefined
        shownSize = 0
        return
    }
    if (s !== shownContent) natural.value = null
    if (s === shownContent) {
        // Same image in a box that changed size. A smaller box keeps what it has; a
        // bigger one loads the sharper version off-screen; the current image
        // stays visible until swapWhenDecoded swaps it in.
        if (size <= shownSize) return
        shownSize = size
        if (loadTimer) clearTimeout(loadTimer)
        loadTimer = null
        swapWhenDecoded(buildUrl(s, size))
        return
    }
    if (loadTimer) clearTimeout(loadTimer)
    shownContent = s
    shownSize = size
    const url = buildUrl(s, size)
    if (loadedUrlCache.has(url)) {
        // Loaded before (in browser cache) → show instantly, no white frame. This is what
        // keeps an UNCHANGED image from flickering when the cell remounts/recycles.
        activeUrl.value = url
        loadedUrl.value = url
        return
    }
    // Genuinely new image → straight onto the visible <img>: a hidden 0x0 preload gets a low
    // fetch priority, then costs a second decode and paint once it swaps in.
    activeUrl.value = ''
    loadedUrl.value = url
}, { immediate: true })

onUnmounted(() => {
    if (loadTimer) clearTimeout(loadTimer)
    activeUrl.value = ''
})

// The crop box (fit in the cell) and the whole image drawn behind it, shifted so only the
// rectangle shows.
const cropStyle = computed(() => {
    const c = crop.value
    if (!c) return null
    const cw = Math.max(c.x1 - c.x0, 1e-3), ch = Math.max(c.y1 - c.y0, 1e-3)
    const n = natural.value
    const ratio = n ? (n.w * cw) / (n.h * ch) : cw / ch
    const divRatio = props.width / props.height
    const box = divRatio > ratio ? { w: props.height * ratio, h: props.height } : { w: props.width, h: props.width / ratio }
    const imgW = box.w / cw, imgH = box.h / ch
    return {
        box: { width: box.w + 'px', height: box.h + 'px', visibility: (n ? 'visible' : 'hidden') as 'visible' | 'hidden' },
        img: { width: imgW + 'px', height: imgH + 'px', left: -c.x0 * imgW + 'px', top: -c.y0 * imgH + 'px' },
    }
})

const imageSize = computed(() => {
    if (!imageWidth.value || !imageHeight.value) return { w: 0, h: 0 }
    const imgRatio = imageWidth.value / imageHeight.value
    const divRatio = props.width / props.height
    // cover: scale on the axis that still leaves a gap, so the image overflows the other one
    // (cropped by the container) — the exact mirror of the fit case below.
    if (props.cover) {
        if (divRatio > imgRatio) return { w: props.width, h: props.width / imgRatio }
        return { w: props.height * imgRatio, h: props.height }
    }
    if (divRatio > imgRatio) return { w: props.height * imgRatio, h: props.height }
    return { w: props.width, h: props.width / imgRatio }
})

const loadedImageUrl = computed(() => loadedUrl.value)

function onVisibleLoad(e?: Event) {
    if (loadedUrl.value) loadedUrlCache.add(loadedUrl.value)
    const img = e?.target as HTMLImageElement | undefined
    if (img?.naturalWidth && img.naturalHeight) natural.value = { w: img.naturalWidth, h: img.naturalHeight }
}

// Swap the shown image for a sharper one only once it is decoded. Setting the visible <img>'s
// src to a cached but undecoded file blanks it for a frame (the flash while zooming).
function swapWhenDecoded(url: string) {
    activeUrl.value = url
    const img = new Image()
    img.src = url
    const swap = () => {
        if (activeUrl.value !== url) return
        loadedUrl.value = url
        loadedUrlCache.add(url)
        activeUrl.value = ''
    }
    img.decode().then(swap, swap)
}
</script>

<template>
    <div class="center-container" :class="{ 'cover-crop': props.cover }"
        :style="{ width: props.width + 'px', height: props.height + 'px', cursor: props.noClick ? 'inherit' : 'pointer' }">
        <div v-if="cropStyle" class="crop-box"
            :style="{ ...cropStyle.box, border: props.border > 0 ? (props.border + 'px solid var(--border-color)') : 'none' }">
            <img v-if="loadedImageUrl" :src="loadedImageUrl" class="crop-img" :style="cropStyle.img"
                decoding="async" @load="onVisibleLoad">
        </div>
        <div v-else class="center-content">
            <img v-if="loadedImageUrl" :src="loadedImageUrl"
                :style="{ width: imageSize.w + 'px', height: imageSize.h + 'px', border: props.border > 0 ? (props.border + 'px solid var(--border-color)') : 'none', borderRadius: props.border > 0 ? '3px' : '' }"
                decoding="async" @load="onVisibleLoad">
        </div>
    </div>
</template>

<style scoped>
.center-container {
    text-align: center;
    margin: 0;
    display: flex;
    align-items: center;
    justify-content: center;
}

.crop-box {
    position: relative;
    overflow: hidden;
    box-sizing: content-box;
}

.crop-box img.crop-img {
    position: absolute;
    max-width: none;
}

.center-content {
    margin: 0;
    padding: 0;
    display: inline-block;
}

/* Cover mode: the image is deliberately larger than the box on one axis, so the box must clip
   it and the fit-mode max-width clamp must not shrink it back. Centred, so it crops evenly. */
.cover-crop {
    overflow: hidden;
}

.cover-crop img {
    max-width: none;
}

img {
    max-width: 100%;
    height: auto;
    vertical-align: middle;
}
</style>
