<script setup lang="ts">
import { computed } from 'vue'
import { Instance, Property } from '@/data/models'
import PointMapSelection from './PointMapSelection.vue'
import type { SheetProgress } from '@/mixins/mapview/AtlasLayerManager'
import ActionButton2 from '../actions/ActionButton2.vue'
import RangeInput from '../inputs/RangeInput.vue'
import WithToolTip from '../tooltips/withToolTip.vue'
import { useMediaStore } from '@/data/stores/mediaStore'

const media = useMediaStore()

const props = defineProps<{
    selectedMap: number | null
    hasMaps: boolean
    // Images the 'map' action runs on (the collection's current content). A getter, so the
    // list is materialised on click instead of on every tree tick.
    images: () => Instance[]
    // Border width of the rendered images, controlled by the header-bar slider.
    borderWidth: number
    // How much the HD preview grows over the hovered image, same slider treatment.
    hoverScale: number
    // Dot size multiplier; null outside point mode, which hides the slider.
    pointSize: number | null
    // Grid cells per image; null outside the grid layout, which hides the slider.
    gridDensity: number | null
    // Stretch of the projection; null in the grid layout, which hides the slider.
    mapSpread: number | null
    // Properties the timeline can use for its axis; null outside the timeline, which hides the choice.
    timeProperties: Property[] | null
    timePropertyId: number | null
    // Loading of the small images of the map, null before the first map.
    imageLoad: SheetProgress | null
    // Score threshold of the active similarity search; null without one, which hides the slider.
    scoreFilter: { min: number, max: number, value: number, shown: number, total: number } | null
}>()

const emits = defineEmits([
    'update:selectedMap',
    'update:borderWidth',
    'update:hoverScale',
    'update:pointSize',
    'update:gridDensity',
    'update:mapSpread',
    'update:scoreThreshold',
    'update:timePropertyId',
])

function deleteMap() {
    if (props.selectedMap == null) return
    media.deleteMap(props.selectedMap)
}

async function updateMap(event) {
    if (event?.kind !== 'map_created') return
    await media.loadMaps()
    emits('update:selectedMap', event.mapId)
}

const loadPercent = computed(() => {
    const load = props.imageLoad
    if (!load?.total) return 100
    return Math.floor(100 * (load.loaded + load.failed) / load.total)
})

</script>

<template>
    <div class="map-header-bar">
        <ActionButton2 action="map" class="bb ps-1 pe-1" style="font-size: 14px;" :no-border="true" @call="updateMap" :images="props.images">
            <i class="bi bi-boxes me-1" /> {{ $t('map.create') }}
        </ActionButton2>

        <WithToolTip v-if="loadPercent < 100" message="map.images_loading">
            <span class="score-info num"><i class="bi bi-images me-1"></i>{{ loadPercent }}%</span>
        </WithToolTip>
        <WithToolTip v-else-if="props.imageLoad?.failed" message="map.images_failed">
            <i class="bi bi-exclamation-triangle-fill load-failed"></i>
        </WithToolTip>

        <div v-if="props.hasMaps" style="min-width: 150px;" class="map-select">
            <PointMapSelection :model-value="props.selectedMap"
                @update:model-value="emits('update:selectedMap', $event)" />
        </div>

        <WithToolTip v-if="props.hasMaps" message="map.delete_map">
            <div class="tool sb" @click="deleteMap">
                <i class="bi bi-trash" style="opacity: 0.8;"></i>
            </div>
        </WithToolTip>

        <WithToolTip v-if="props.hasMaps" message="map.border_width" class="border-width-control d-flex align-items-center">
            <i class="bi bi-border-outer me-1" style="font-size: 13px;"></i>
            <RangeInput :min="0" :max="0.5" :step="0.005" :model-value="props.borderWidth"
                @update:model-value="emits('update:borderWidth', $event)" />
        </WithToolTip>

        <WithToolTip v-if="props.hasMaps" message="map.hover_scale" class="border-width-control d-flex align-items-center">
            <i class="bi bi-zoom-in me-1" style="font-size: 13px;"></i>
            <RangeInput :min="1" :max="6" :step="0.1" :model-value="props.hoverScale"
                @update:model-value="emits('update:hoverScale', $event)" />
        </WithToolTip>

        <WithToolTip v-if="props.hasMaps && props.pointSize != null" message="map.point_size" class="border-width-control d-flex align-items-center">
            <i class="bi bi-circle-fill me-1" style="font-size: 9px;"></i>
            <RangeInput :min="0.2" :max="3" :step="0.05" :model-value="props.pointSize"
                @update:model-value="emits('update:pointSize', $event)" />
        </WithToolTip>

        <WithToolTip v-if="props.hasMaps && props.gridDensity != null" message="map.grid_density" class="border-width-control d-flex align-items-center">
            <i class="bi bi-arrows-angle-expand me-1" style="font-size: 13px;"></i>
            <RangeInput :min="1" :max="30" :step="0.1" :model-value="props.gridDensity"
                @update:model-value="emits('update:gridDensity', $event)" />
        </WithToolTip>

        <WithToolTip v-if="props.hasMaps && props.mapSpread != null" message="map.spread" class="border-width-control d-flex align-items-center">
            <i class="bi bi-arrows-angle-expand me-1" style="font-size: 13px;"></i>
            <RangeInput :min="1" :max="50" :step="0.5" :model-value="props.mapSpread"
                @update:model-value="emits('update:mapSpread', $event)" />
        </WithToolTip>

        <WithToolTip v-if="props.hasMaps && props.timeProperties?.length" message="map.time_property" class="border-width-control d-flex align-items-center">
            <i class="bi bi-clock-history" style="font-size: 13px;"></i>
            <select class="time-select" :value="props.timePropertyId ?? ''"
                @change="emits('update:timePropertyId', Number(($event.target as HTMLSelectElement).value))">
                <option v-for="p in props.timeProperties" :key="p.id" :value="p.id">{{ p.name }}</option>
            </select>
        </WithToolTip>

        <WithToolTip v-if="props.hasMaps && props.scoreFilter" message="map.score_threshold" class="border-width-control d-flex align-items-center">
            <i class="bi bi-funnel me-1" style="font-size: 13px;"></i>
            <RangeInput :min="props.scoreFilter.min" :max="props.scoreFilter.max" :step="0.01" :live="true"
                :model-value="props.scoreFilter.value" @update:model-value="emits('update:scoreThreshold', $event)" />
            <span class="score-info num">{{ props.scoreFilter.value.toFixed(2) }} · {{ props.scoreFilter.shown }}/{{ props.scoreFilter.total }}</span>
        </WithToolTip>
    </div>
</template>

<style scoped>
.map-header-bar {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 3px 3px;
    background: var(--bg-primary);
    border-bottom: 1px solid var(--border-color);
    flex-shrink: 0;
}

.tool {
    color: var(--text-primary);
    line-height: 100%;
    padding: 3px;
    border-radius: var(--radius-sm);
    cursor: pointer;
    transition: all 0.2s ease;
    display: flex;
    align-items: center;
    justify-content: center;
}

.tool:hover {
    background-color: var(--hover-bg);
}

.map-select {
    background-color: var(--island-surface);
    border-radius: var(--radius-sm);
}

.border-width-control {
    color: var(--text-tertiary);
    cursor: pointer;
    padding: 3px;
    gap: 6px;
}

.border-width-control :deep(.custom-slider) {
    width: 90px;
}

.time-select {
    max-width: 160px;
    font-size: 12px;
    color: var(--text-primary);
    background: var(--island-surface);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    padding: 1px 4px;
}

.load-failed {
    color: var(--warning, #e0a100);
}

.score-info {
    font-size: 12px;
    white-space: nowrap;
}
</style>
