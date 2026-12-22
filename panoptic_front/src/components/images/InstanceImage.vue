<script setup lang="ts">
/**
 * One instance in a cell: a mosaic of its images when it has several and the view asks for it
 * (instanceViewKey), else its cover. An instance with several images shows how many in the
 * bottom-right corner, whatever the mode.
 */
import { computed, inject } from 'vue'
import CenteredImage from './CenteredImage.vue'
import MosaicImage from './MosaicImage.vue'
import { useRowColumnStore } from '@/data/composables/useRows'
import { imageCoverKey, instanceViewKey } from './instanceView'

const props = defineProps<{
    instanceId: number
    width: number
    height: number
}>()

const col = useRowColumnStore()
const viewMode = inject(instanceViewKey, () => 'single' as const)

const images = computed(() => {
    col.imagesVersion
    const slot = col.slotMap.get(props.instanceId)
    return slot === undefined ? [] : col.imagesOf(slot)
})
const mode = computed(() => viewMode())
const coverMode = inject(imageCoverKey, () => false)
</script>

<template>
    <div class="instance-image" :style="{ width: props.width + 'px', height: props.height + 'px' }">
        <MosaicImage v-if="mode !== 'single' && images.length > 1" :instance-id="props.instanceId" :images="images"
            :mode="mode" :width="props.width" :height="props.height" :show-hidden="false" />
        <CenteredImage v-else :instance-id="props.instanceId" :width="props.width" :height="props.height"
            :cover="coverMode()" />
        <div v-if="images.length > 1" class="image-count num">{{ images.length }}</div>
    </div>
</template>

<style scoped>
.instance-image {
    position: relative;
}

.image-count {
    position: absolute;
    right: 3px;
    bottom: 3px;
    min-width: 18px;
    padding: 0 5px;
    border-radius: 9px;
    background-color: rgba(0, 0, 0, 0.6);
    color: white;
    font-size: 11px;
    line-height: 18px;
    text-align: center;
    pointer-events: none;
}
</style>
