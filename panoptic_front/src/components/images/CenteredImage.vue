<script lang="ts">
// Module-level cache of URLs that have already loaded at least once (and are therefore in
// the browser's HTTP cache). Lets a freshly-mounted/recycled cell show the image instantly
// instead of blanking while it reloads — the main source of flicker during live updates.
const loadedUrlCache = new Set<string>()
</script>

<script setup lang="ts">
import { useRowEntryStore } from '@/data/composables/useRows'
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
    // Another image of the instance (by content id) instead of its cover. Its
    // size is read from the loaded image.
    contentId?:  number
}>()

const data       = useDataStore()
const instanceStore = useRowEntryStore()
const loadedUrl  = ref<string | null>(null)
const activeUrl  = ref('')
let loadTimer: ReturnType<typeof setTimeout> | null = null

const entryContent = computed(() => instanceStore.instanceData[props.instanceId]?.contentId ?? undefined)
const contentId = computed(() => props.contentId ?? entryContent.value)
// The entry's size is its cover's: another image of the instance has its own.
const ownImage = computed(() => props.contentId === undefined || props.contentId === entryContent.value)
const entry = computed(() => ownImage.value ? instanceStore.instanceData[props.instanceId] : undefined)
// Pixel size of the loaded image, for the ratio of an image whose entry has no size.
const natural = ref<{ w: number, h: number } | null>(null)
const imageWidth  = computed(() => entry.value?.width as number || natural.value?.w)
const imageHeight = computed(() => entry.value?.height as number || natural.value?.h)

// Size asked from the server, rounded up to a power of two: an image keeps the same URL in cells
// a pixel apart (browser cache hits).
const requestSize = computed(() => 2 ** Math.ceil(Math.log2(Math.max(props.width || 0, props.height || 0, 128))))

function buildUrl(contentId: number, size: number): string {
    return `${data.baseImgUrl}${contentId}?size=${size}`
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
        <div class="center-content">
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
