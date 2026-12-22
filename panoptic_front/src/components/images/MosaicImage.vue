<script setup lang="ts">
/**
 * Several images as one box: the instances of a pile (a card of a card level, `slots`) or the
 * images of one instance (`instanceId` + `images`, content ids, cover first). A mosaic of the first images,
 * or the first alone when the mode is single, there is one image, or the box is too small for
 * the tiles to be readable. "+N" on the last tile counts the images the mosaic does not show.
 */
import { computed } from 'vue'
import CenteredImage from './CenteredImage.vue'
import { useRowColumnStore } from '@/data/composables/useRows'
import { GroupViewMode } from '@/components/scrollers/types'
import { MOSAIC_GAP, mosaicLayout } from './mosaicLayout'

const props = defineProps<{
    slots?: number[]
    instanceId?: number
    images?: number[]
    mode: GroupViewMode
    width: number
    height: number
    // "+N" on the last tile for the images left out (default on). An instance shows its total
    // in a badge instead (InstanceImage).
    showHidden?: boolean
}>()

// Below this, a tile shows too little of its image: the mosaic falls back to a smaller mode.
const MIN_TILE = 28

const col = useRowColumnStore()

// The images, by position: an instance id, and the content to draw when it is not its cover.
type Item = { id: number | undefined, contentId?: number }
const items = computed<Item[]>(() => props.images && props.instanceId !== undefined
    ? props.images.map(contentId => ({ id: props.instanceId, contentId }))
    : (props.slots ?? []).map(slot => ({ id: col.instanceIds()[slot] })))
// The layout places positions in `items`.
const positions = computed(() => items.value.map((_, i) => i))
const layout = computed(() => mosaicLayout(positions.value, positions.value.length, props.mode, props.width, props.height, MIN_TILE))
const idOf = (pos: number) => items.value[pos]?.id
const contentOf = (pos: number) => items.value[pos]?.contentId
const lastTile = computed(() => {
    const l = layout.value
    return l ? (l.tiles.length ? l.tiles[l.tiles.length - 1].slot : l.big?.slot) : undefined
})
</script>

<template>
    <div v-if="layout" class="mosaic" :style="{ gap: MOSAIC_GAP + 'px', width: props.width + 'px', height: props.height + 'px' }">
        <div v-if="layout.big && idOf(layout.big.slot) !== undefined" class="tile">
            <CenteredImage :instance-id="idOf(layout.big.slot)!" :content-id="contentOf(layout.big.slot)"
                :width="layout.big.width" :height="layout.big.height" :no-click="true" :cover="true" />
        </div>
        <div class="mosaic-grid" :style="{ gap: MOSAIC_GAP + 'px', width: layout.gridWidth + 'px' }">
            <template v-for="tile in layout.tiles" :key="'m' + tile.slot">
                <div v-if="idOf(tile.slot) !== undefined" class="tile">
                    <CenteredImage :instance-id="idOf(tile.slot)!" :content-id="contentOf(tile.slot)"
                        :width="tile.width" :height="tile.height" :no-click="true" :cover="true" />
                    <div v-if="props.showHidden !== false && layout.hidden && tile.slot === lastTile" class="more num">+{{ layout.hidden }}</div>
                </div>
            </template>
        </div>
    </div>
    <CenteredImage v-else-if="idOf(0) !== undefined" :instance-id="idOf(0)!" :content-id="contentOf(0)"
        :width="props.width" :height="props.height" />
</template>

<style scoped>
.mosaic {
    display: flex;
    flex-direction: row;
    align-items: center;
    justify-content: center;
    background-color: var(--bg-subtle, #f3f4f6);
}

.mosaic-grid {
    display: flex;
    flex-wrap: wrap;
    align-content: center;
    justify-content: center;
}

/* Each tile keeps exactly the size computed for it: no flex shrink/grow. */
.mosaic > *,
.mosaic-grid > * {
    flex: 0 0 auto;
}

.tile {
    position: relative;
}

.more {
    position: absolute;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    background-color: rgba(0, 0, 0, 0.45);
    color: white;
    font-size: 13px;
    pointer-events: none;
}
</style>
