<script setup lang="ts">
// A single view island root node — wraps the image visualisation in a growing
// island card. Used once per pane in the center view split. Each pane renders
// one of the tab's views (Pillar F): its own type + imageSize + mapOptions.
import { computed, onMounted, onUnmounted, provide, ref } from 'vue'
import { viewModalScopeKey } from '@/data/composables/viewModal'
import IslandPanel from '@/layouts/IslandPanel.vue'
import RangeInput from '@/components/inputs/RangeInput.vue'
import ViewSelectionDropdown from '@/components/layoutpanels/ViewSelectionDropdown.vue'
import TreeScroller from '@/components/scrollers/tree/TreeScroller.vue'
import GridScroller from '@/components/scrollers/grid/GridScroller.vue'
import GraphView from '@/components/graphview/GraphView.vue'
import DendroView from '@/components/dendroview/DendroView.vue'
import MapView from '@/components/mapview/MapView.vue'
import RecommendView from '@/components/layoutpanels/RecommendView.vue'
import GroupView from '@/components/layoutpanels/GroupView.vue'
import wTT from '@/components/tooltips/withToolTip.vue'
import ViewLoadingOverlay from '@/components/loading/ViewLoadingOverlay.vue'
import { useCurrentTab } from '@/data/composables/useCurrentTab'
import { rowKindKey } from '@/data/composables/useRows'
import { rowSource } from '@/data/stores/columnStore'
import { DEFAULT_INSTANCE_VIEW, imageCoverKey, instanceViewKey } from '@/components/images/instanceView'
import { VIEW_MODES } from '@/components/scrollers/types'

const props = defineProps<{
    viewIndex: number
}>()

provide(viewModalScopeKey, props.viewIndex)

const tab = useCurrentTab()
const view = computed(() => tab.value?.state.views[props.viewIndex] ?? null)
// The collection this pane renders (M4): may differ from the other pane's.
const collection = computed(() => tab.value?.collectionForView(props.viewIndex) ?? null)
// Rows of this pane's collection (instances or files). The views below are keyed by it, so
// they are rebuilt on the matching row store when it changes.
const rowKind = computed(() => collection.value?.rowKind ?? 'instance')
provide(rowKindKey, () => rowKind.value)
// Every view reads the rows of the collection's level. No view
// is refused on a level today; this is where one would be (it then shows
// main.rows.level_view_unavailable instead of the view).
const instanceOnlyView = computed(() => false)
// Map points are per image: a subcontent sits at its file's position.
const mapParentNotice = computed(() => rowKind.value === 'subcontent' && view.value?.type == 'map')

// The group view was previously named "cluster"; views persisted before the rename still
// carry that type, so both values map to it.
const isGroupView = computed(() => view.value?.type == 'group' || view.value?.type == 'cluster')

// How this pane draws an instance with several images (cells read it through instanceViewKey).
const instanceView = computed(() => view.value?.instanceView ?? DEFAULT_INSTANCE_VIEW)
provide(instanceViewKey, () => instanceView.value)
// Tree view only: images fill their cell (cropped).
const imageCover = computed(() => view.value?.type == 'tree' && (view.value?.imageCover ?? false))
provide(imageCoverKey, () => imageCover.value)
const instanceViewIcon = computed(() => VIEW_MODES.find(m => m.mode === instanceView.value)?.icon ?? 'bi-square')

function cycleInstanceView() {
    if (!view.value) return
    const i = VIEW_MODES.findIndex(m => m.mode === instanceView.value)
    view.value.instanceView = VIEW_MODES[(i + 1) % VIEW_MODES.length].mode
}

function toggleImageCover() {
    if (!view.value) return
    view.value.imageCover = !(view.value.imageCover ?? false)
}

function toggleStickyGroups() {
    if (!view.value) return
    view.value.stickyGroups = !(view.value.stickyGroups ?? true)
}

function toggleProperties() {
    if (!view.value) return
    view.value.showProperties = !view.value.showProperties
}

// Switch this pane to the reco view, targeting the clicked group. Remember the
// current view type so the reco close button can restore it.
function openReco(groupId: number) {
    if (!tab.value || !view.value) return
    view.value.recoOptions.selectedGroupId = groupId
    view.value.recoOptions.previousType = view.value.type
    tab.value.setViewType(props.viewIndex, 'reco')
}

// Close the reco view, restoring the view type it was opened from (or tree).
function closeReco() {
    if (!tab.value || !view.value) return
    tab.value.setViewType(props.viewIndex, view.value.recoOptions.previousType ?? 'tree')
}

const containerRef = ref<HTMLElement>()
const dimensions = ref({ width: 0, height: 0 })
// A file row has no instance property, a subcontent row only the user file properties:
// the others are left out of the view.
const visibleProperties = computed(() => {
    const all = tab.value?.getVisibleProperties() ?? []
    if (rowKind.value === 'instance') return all
    const source = rowSource(rowKind.value)
    return all.filter(p => source.applies(p))
})

function onResize(entries: ResizeObserverEntry[]) {
    for (const entry of entries) {
        const { width, height } = entry.contentRect
        dimensions.value = { width, height }
    }
}

let observer: ResizeObserver | null = null

onMounted(() => {
    if (containerRef.value) {
        observer = new ResizeObserver(onResize)
        observer.observe(containerRef.value)
    }
})

onUnmounted(() => {
    if (observer && containerRef.value) {
        observer.unobserve(containerRef.value)
    }
})

</script>

<template>
    <IslandPanel grow>
        <template #header>
            <div class="view-header-bar" v-if="view">
                <!-- View type selection dropdown -->
                <ViewSelectionDropdown :view-index="props.viewIndex" />

                <!-- Image size range -->
                <div class="ms-3 d-flex align-items-center">
                    <wTT message="main.menu.image_size_tooltip" :click="false">
                        <div class="bi bi-aspect-ratio me-1"></div>
                    </wTT>
                    <RangeInput :min="30" :max="500" v-model="view.imageSize" />
                </div>

                <!-- Toggle properties visibility -->
                <wTT :message="'main.nav.toggle_properties'" pos="bottom">
                    <button class="tab-tool" @click="toggleProperties">
                        <i :class="view.showProperties ? 'bi bi-eye' : 'bi bi-eye-slash'"></i>
                    </button>
                </wTT>

                <!-- Instance rows: instances with several images as a mosaic or their cover -->
                <wTT v-if="rowKind === 'instance' && (view.type == 'tree' || view.type == 'grid')"
                    :message="'main.nav.instance_view_' + instanceView.replace('-', '_')" pos="bottom">
                    <button class="tab-tool" @click="cycleInstanceView">
                        <i class="bi" :class="instanceViewIcon"></i>
                    </button>
                </wTT>

                <!-- Tree view: images fill their cell (cropped) or show whole -->
                <wTT v-if="view.type == 'tree'" :message="imageCover ? 'main.nav.image_cover_on' : 'main.nav.image_cover_off'" pos="bottom">
                    <button class="tab-tool" @click="toggleImageCover">
                        <i class="bi" :class="imageCover ? 'bi-arrows-fullscreen' : 'bi-fullscreen-exit'"></i>
                    </button>
                </wTT>

                <!-- Tree view: sticky group headers on / off -->
                <wTT v-if="view.type == 'tree'" :message="'main.nav.toggle_sticky_groups'" pos="bottom">
                    <button class="tab-tool" @click="toggleStickyGroups">
                        <i :class="(view.stickyGroups ?? true) ? 'bi bi-pin-angle-fill' : 'bi bi-pin-angle'"></i>
                    </button>
                </wTT>

                <div class="flex-grow-1"></div>

                <!-- Split view: each pane closes on its own, the other one stays -->
                <wTT v-if="tab?.state.splitView" message="main.nav.close_view" pos="bottom">
                    <button class="tab-tool" @click="tab?.closeView(props.viewIndex)">
                        <i class="bi bi-x-lg"></i>
                    </button>
                </wTT>
                <wTT v-else message="main.nav.split_view" pos="bottom">
                    <button class="tab-tool" @click="tab && (tab.state.splitView = true)">
                        <i class="bi bi-columns"></i>
                    </button>
                </wTT>
            </div>
        </template>

        <div ref="containerRef" class="view-container">
            <ViewLoadingOverlay :row-kind="rowKind" />
            <div v-if="tab && view && collection && view.type == 'tree' && dimensions.width > 0"
                style="padding-left: 0.45rem">
                <TreeScroller :key="rowKind" input-key="view-panel-tree" :manager="collection" :image-size="view.imageSize"
                    :height="dimensions.height" :width="dimensions.width"
                    :properties="view.showProperties ? visibleProperties : []" :hide-if-modal="true"
                    :sticky="view.stickyGroups ?? true" @reco="openReco" />

            </div>

            <div v-if="tab && view && collection && view.type == 'grid' && dimensions.width > 0" class="grid-container">
                <GridScroller :key="rowKind" :tab="tab" :image-size="view.imageSize" :manager="collection" :height="dimensions.height"
                    :width="dimensions.width" :selected-properties="view.showProperties ? visibleProperties : []"
                    class="p-0 m-0" :show-images="true" />
            </div>

            <div v-if="tab && view && collection && view.type == 'graph' && dimensions.height > 0"
                style="padding-left: 0.45rem; padding-top: var(--spacing-xs);">
                <GraphView :key="rowKind" :collection="collection" :height="dimensions.height - 15" :view="view" />
            </div>
            <DendroView v-if="tab && view && collection && view.type == 'dendro' && dimensions.width > 0" :key="rowKind"
                :collection="collection" :view="view" :width="dimensions.width" :height="dimensions.height - 15"
                :properties="view.showProperties ? visibleProperties : []" />
            <div v-if="instanceOnlyView" class="p-3 text-secondary">{{ $t('main.rows.level_view_unavailable') }}</div>
            <div v-if="mapParentNotice" class="map-level-notice text-secondary">{{ $t('main.rows.map_parent_content') }}</div>
            <MapView v-if="tab && view && collection && view.type == 'map' && !instanceOnlyView" :key="rowKind" :collection="collection"
                :map-options="view.mapOptions" :image-size="view.imageSize" />

            <div v-if="tab && view && collection && view.type == 'reco' && dimensions.width > 0 && !instanceOnlyView"
                style="padding-left: 0.45rem">
                <RecommendView :key="rowKind" :tab="tab" :collection="collection" :reco-options="view.recoOptions"
                    :image-size="view.imageSize"
                    :width="dimensions.width - 32" :height="dimensions.height - 15" @close="closeReco" />
            </div>

            <div v-if="tab && view && collection && isGroupView && dimensions.width > 0 && !instanceOnlyView" style="padding-left: 0.45rem">
                <GroupView :key="rowKind" :tab="tab" :collection="collection" :cluster-options="view.clusterOptions"
                    :image-size="view.imageSize"
                    :properties="view.showProperties ? visibleProperties : []" :width="dimensions.width"
                    :height="dimensions.height - 15" />
            </div>

        </div>
    </IslandPanel>
</template>

<style scoped>
.map-level-notice {
    position: absolute;
    z-index: 5;
    bottom: 8px;
    left: 50%;
    transform: translateX(-50%);
    padding: 2px 10px;
    font-size: 12px;
    background: var(--bg-primary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    pointer-events: none;
}

.view-header-bar {
    display: flex;
    align-items: center;
    padding-left: var(--spacing-xs);
    background-color: var(--bg-secondary);
}

/* Compact, borderless icon button for the properties toggle eye. */
.tab-tool {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 22px;
    height: 22px;
    border: none !important;
    background: none;
    border-radius: var(--radius-sm);
    color: var(--text-secondary);
    font-size: 14px;
    line-height: 1;
    cursor: pointer;
    transition: background-color var(--transition-fast), color var(--transition-fast);
}

.tab-tool:hover {
    background-color: var(--hover-bg);
    color: var(--text-primary);
}

.view-container {
    position: relative;
    flex: 1;
    min-width: 0;
    min-height: 0;
    overflow: hidden;
    /* Same inset as FilterPanel's .filter-row, so the scroller's content edges line up
       with the filter row above it inside the identically-sized island bodies. */
    padding: 0 0px;
}

.grid-container {
    height: 100%;
    overflow-y: hidden;
    overflow-x: overlay;
}

.tool-sm {
    color: rgb(0, 0, 0);
    line-height: 100%;
    padding: 5px;
    border-radius: 5px;
    cursor: pointer;
    transition: all 0.2s ease;
    display: flex;
    align-items: center;
    justify-content: center;
}

.tool:hover,
.tool-sm:hover {
    background-color: rgba(137, 176, 205, 0.4);
}

.selected,
.selected:hover {
    color: rgb(255, 255, 255);
    background-color: #384955;
}
</style>
