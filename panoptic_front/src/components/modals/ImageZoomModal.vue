<script setup lang="ts">
import { computed, onMounted, provide, reactive } from 'vue';
import { rowKindKey } from '@/data/composables/useRows';
import CenteredImage from '../images/CenteredImage.vue';
import { zoomModal } from './zoomModal';


const image = computed(() => zoomModal.image)
// The modal is outside the views: read the image from the rows of the view that opened it.
provide(rowKindKey, () => zoomModal.kind)
const rect = reactive({ width: 500, height: 500 })

onMounted(onWindowResize)
onMounted(() => window.addEventListener('resize', onWindowResize))

function onWindowResize() {
    rect.width = window.innerWidth
    rect.height = window.innerHeight
}


</script>

<template>
    <div v-if="zoomModal.open" class="p-modal">
        <div class="w-100 h-100" v-if="image" style="padding: 28px;">
            <CenteredImage :key="zoomModal.kind" :instance-id="image.id" :width="rect.width - 56" :height="rect.height - 56" :border="4" :is-zoom="true" />
        </div>
    </div>
</template>

<style scoped>
.p-modal {
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    bottom: 0;
    background-color: rgba(0, 0, 0, 0.77);
    z-index: 9999;
}
</style>
