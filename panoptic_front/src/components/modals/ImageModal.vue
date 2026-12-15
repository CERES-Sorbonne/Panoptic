<script setup lang="ts">
import { ModalId, PropertyType } from '@/data/models';
import { ShallowRef, computed, nextTick, provide, reactive, ref, shallowRef, watch } from 'vue';
import CenteredImage from '../images/CenteredImage.vue';
import ImageProperties from './image/ImageProperties.vue';
import ImageDisplay from './image/ImageDisplay.vue';
import PanelBox from './image/PanelBox.vue';
import Similarity from './image/Similarity.vue';
import Instances from './image/Instances.vue';
import SelectionStamp from '../selection/SelectionStamp.vue';
import wTT from '../tooltips/withToolTip.vue';
import { ImageIterator, SelectedImages } from '@/core/GroupManager';
import { Instance } from '@/data/models';
import { usePanopticStore } from '@/data/stores/panopticStore';
import { keyState } from '@/data/composables/keyState';
import Modal2 from './Modal2.vue';
import { useDataStore } from '@/data/stores/dataStore';
import { useModalStore } from '@/data/stores/modalStore';
import { RowKind, rowStore } from '@/data/stores/columnStore';
import { entryStore } from '@/data/stores/instanceStore';
import { rowKindKey } from '@/data/composables/useRows';
import LevelInfo from './image/LevelInfo.vue';
import LevelScope from '@/components/data/LevelScope.vue';
import NumText from '@/components/utils/NumText.vue';
import InstanceData from '@/components/data/InstanceData.vue';
import { useResizeObserver } from '@vueuse/core';

const panoptic = usePanopticStore()
const data = useDataStore()
const modal = useModalStore()

// Instance ids currently listed by the Similarity panel (piles expanded). The panel owns its
// own flat state now, so the modal just mirrors what it reports; used by paint/hover, which
// act on the whole similar set when nothing is explicitly selected.
const similarIds = shallowRef<number[]>([])

const PANELS_KEY = 'image_modal_panels'
const PROPERTIES_WIDTH = 400
const HISTORY_WIDTH = 140
// Height a bottom panel gets when there is room for it. Two open panels share the
// dock, which never eats more than two thirds of the modal.
const DOCK_PANEL_HEIGHT = 340
const DOCK_MAX_RATIO = 0.65

const historyElem = ref(null)
const centerElem = ref(null)
const centerHeight = ref(0)
const visibleProperties = reactive({})
// What the modal is showing. An ImageIterator carries a position in a group tree (so next/prev
// work); a bare { slot } is a target with no position — used by the flat similarity list, where
// arrow navigation would imply an adjacency that isn't on screen.
// `rowKind` names the level of the slot (instance, file or subimage rows; missing = instance).
type ImageTarget = ImageIterator | { slot: number, rowKind?: RowKind }
const navigationHistory: ShallowRef<ImageTarget[]> = ref([])
const iterator: ShallowRef<ImageTarget> = ref(null)

// Level of a target and of the shown row (opti/sql-changes.md §7 step 4): the modal reads that
// level's rows and entries; the content below is keyed by it, so its components re-read them.
function kindOf(target: ImageTarget | null | undefined): RowKind {
    if (!target) return 'instance'
    return target instanceof ImageIterator ? target.rowKind : (target.rowKind ?? 'instance')
}
const rowKind = computed(() => kindOf(iterator.value))
provide(rowKindKey, () => rowKind.value)
const col = computed(() => rowStore(rowKind.value))
const instanceStore = computed(() => entryStore(rowKind.value))
const isInstance = computed(() => rowKind.value === 'instance')
// Similarity results are by hash, so they land on instance and file rows (not on crops).
const hasSimilar = computed(() => rowKind.value !== 'subimage')
function idOf(target: ImageTarget): number {
    return rowStore(kindOf(target)).instanceIds()[target.slot]
}
// The iterator, when the current target actually is one — gates navigation.
const navIterator = computed(() => iterator.value instanceof ImageIterator ? iterator.value : null)
const preview = shallowRef<SelectedImages>({})

// Which side panels are open. Nothing but the image by default; the choice is
// remembered so the modal reopens the way the user left it.
const panels = reactive({
    properties: false,
    similar: false,
    instances: false,
    history: true
})
loadPanels()

const active = computed(() => panoptic.openModalId == ModalId.IMAGE)

const currentInstanceId = computed(() => {
    const target = iterator.value
    if (!target) return undefined
    if (target instanceof ImageIterator && !target.isValid) return undefined
    return col.value.instanceIds()[target.slot]
})
// The current instance plus its left / right neighbours, so their values are already in the
// store when the arrows land on them. Neighbours only when arrows can reach them (canNavigate).
const currentInstanceIds = computed(() => {
    const current = currentInstanceId.value
    if (current === undefined) return []
    const ids = [current]
    if (!canNavigate()) return ids
    const instanceIds = col.value.instanceIds()
    for (const neighbour of [navIterator.value.prevImages(), navIterator.value.nextImages()]) {
        const id = neighbour ? instanceIds[neighbour.slot] : undefined
        if (id !== undefined && !ids.includes(id)) ids.push(id)
    }
    return ids
})
const allPropIds = computed(() => data.propertyList.map(p => p.id))
const image = computed(() => instanceStore.value.instanceData[currentInstanceId.value])

const showHistory = computed(() => navigationHistory.value.length > 0)
const showHistoryPanel = computed(() => showHistory.value && panels.history)

// Similar images: instance and file rows. The `instances` panel: the instances of the image on
// instance rows; on a file or subimage row its level panel (paths and instances / crop over the parent).
const dockPanelCount = computed(() => (hasSimilar.value && panels.similar ? 1 : 0)
    + (panels.instances ? 1 : 0))
// Bottom panels, top to bottom, each with its own height: the one the user dragged its top edge
// to (remembered across modals), else an even share of the automatic dock height. When they
// would leave the image less than DOCK_MIN_HEIGHT, they all shrink in proportion.
type DockKey = 'instances' | 'similar'
const DOCK_HEIGHTS_KEY = 'image_modal_dock_heights'
const DOCK_MIN_HEIGHT = 80
const userPanelHeights = reactive<Partial<Record<DockKey, number>>>(loadPanelHeights())
const dockKeys = computed<DockKey[]>(() => {
    const keys: DockKey[] = []
    if (!isInstance.value && panels.instances) keys.push('instances')
    if (hasSimilar.value && panels.similar) keys.push('similar')
    if (isInstance.value && panels.instances) keys.push('instances')
    return keys
})
const dockMax = computed(() => Math.max(DOCK_MIN_HEIGHT, centerHeight.value - DOCK_MIN_HEIGHT))
const panelHeights = computed(() => {
    const keys = dockKeys.value
    const out: Partial<Record<DockKey, number>> = {}
    if (!keys.length) return out
    const auto = Math.min(Math.round(centerHeight.value * DOCK_MAX_RATIO), keys.length * DOCK_PANEL_HEIGHT)
    let total = 0
    for (const k of keys) {
        out[k] = Math.max(userPanelHeights[k] ?? Math.round(auto / keys.length), DOCK_MIN_HEIGHT)
        total += out[k]
    }
    if (total > dockMax.value) for (const k of keys) out[k] = Math.floor(out[k] * dockMax.value / total)
    return out
})
const dockHeight = computed(() => dockKeys.value.reduce((sum, k) => sum + panelHeights.value[k], 0))

// Global selection ids, reactive via selectionVersion.
const selectedIds = computed(() => {
    void col.value.selectionVersion
    return col.value.getSelectedIds()
})

provide('nextImage', nextImage)
provide('prevImage', prevImage)
provide('showHistory', showHistory)

useResizeObserver(centerElem, (entries) => {
    centerHeight.value = Math.floor(entries[0].contentRect.height)
})

function loadPanels() {
    try {
        const saved = JSON.parse(localStorage.getItem(PANELS_KEY) ?? '{}')
        Object.keys(panels).forEach(k => {
            if (typeof saved[k] == 'boolean') panels[k] = saved[k]
        })
    } catch (e) { /* corrupted or missing state: keep the defaults */ }
}

function togglePanel(key: string) {
    panels[key] = !panels[key]
    localStorage.setItem(PANELS_KEY, JSON.stringify(panels))
}

function loadPanelHeights(): Partial<Record<DockKey, number>> {
    try {
        const saved = JSON.parse(localStorage.getItem(DOCK_HEIGHTS_KEY) ?? '{}')
        return typeof saved == 'object' && saved ? saved : {}
    } catch (e) { return {} }
}

function savePanelHeights() {
    localStorage.setItem(DOCK_HEIGHTS_KEY, JSON.stringify(userPanelHeights))
}

// Drag a bottom panel's top edge: up grows that panel and takes the room from the image, the
// other panel keeps its height.
function startPanelResize(key: DockKey, e: MouseEvent) {
    e.preventDefault()
    const startY = e.clientY
    const startHeight = panelHeights.value[key]
    const others = dockHeight.value - startHeight
    const max = Math.max(DOCK_MIN_HEIGHT, dockMax.value - others)
    // freeze the other panels at their current height, so only this one moves
    for (const k of dockKeys.value) if (k !== key) userPanelHeights[k] = panelHeights.value[k]
    const move = (ev: MouseEvent) => {
        userPanelHeights[key] = Math.min(Math.max(startHeight + startY - ev.clientY, DOCK_MIN_HEIGHT), max)
    }
    const up = () => {
        window.removeEventListener('mousemove', move)
        window.removeEventListener('mouseup', up)
        document.body.style.cursor = ''
        savePanelHeights()
    }
    document.body.style.cursor = 'row-resize'
    window.addEventListener('mousemove', move)
    window.addEventListener('mouseup', up)
}

// Double click on a handle: that panel goes back to its automatic height.
function resetPanelHeight(key: DockKey) {
    delete userPanelHeights[key]
    savePanelHeights()
}

function closePanel(key: string) {
    panels[key] = false
    localStorage.setItem(PANELS_KEY, JSON.stringify(panels))
}

function onHover() {
    preview.value = {}
    const selectedIds = col.value.getSelectedIds()
    if (selectedIds.length) {
        selectedIds.forEach(i => preview.value[i] = true)
    } else {
        similarIds.value.forEach(id => preview.value[id] = true)
    }
}

function onHoverEnd() {
    preview.value = {}
}

function paint(propRef: { propertyId: number, instanceId: number }) {
    // Painting fills the similar images with a value: only meaningful while that panel is open.
    if (!panels.similar) return
    const property = data.properties[propRef.propertyId]
    const entries = instanceStore.value.instanceData
    const value = entries[propRef.instanceId]?.properties[property.id]
    if (value === undefined) return

    let instances = similarIds.value.map(id => entries[id]).filter(Boolean)
    const selectedIds = col.value.getSelectedIds()
    if (selectedIds.length) {
        instances = selectedIds.map(id => entries[id]).filter(Boolean)
    }
    if (property.type == PropertyType.multi_tags) {
        data.setTagPropertyValue(property.id, instances, value)
    } else {
        data.setPropertyValue(property.id, instances, value)
    }
    visibleProperties[property.id] = true
}

function onShow() {
    navigationHistory.value = []
    onModalDataChange(modal.getData(ModalId.IMAGE))
}

function onHide() {
    iterator.value = undefined
    navigationHistory.value = []
    col.value.clearSelection()
}

// Clicking an image in the Similarity panel navigates the modal to it. A flat list has no
// tree position, so we hand over a bare slot: arrows switch off until the modal is reopened
// from a scroller.
function openSimilar(instance: Instance) {
    const slot = col.value.slotMap.get(instance.id)
    if (slot === undefined) return
    onModalDataChange({ slot, rowKind: rowKind.value })
}

async function onModalDataChange(value: ImageTarget) {
    if (panoptic.openModalId != ModalId.IMAGE) return

    if (iterator.value) {
        navigationHistory.value = [...navigationHistory.value, iterator.value]
        await nextTick()
        if (historyElem.value) {
            historyElem.value.scrollTop = historyElem.value.scrollHeight
        }

    }
    iterator.value = value
}

// Navigation needs a position that still exists in the current tree: `next` is defined relative
// to where this image sits. Once the tree has moved under us (the image left its group — e.g. a
// value assignment drained it — or the group itself was rebuilt away), we can't offer a
// neighbour without implying an adjacency that was never on screen. So we do nothing.
function canNavigate() {
    return !!navIterator.value?.isValid && navIterator.value.isCurrent
}

function nextImage() {
    if (!canNavigate()) return
    const next = navIterator.value.nextImages()
    if (next) {
        iterator.value = next
        clearNavigationHistory()
    }
}

function prevImage() {
    if (!canNavigate()) return
    const prev = navIterator.value.prevImages()
    if (prev) {
        iterator.value = prev
        clearNavigationHistory()
    }
}

function clearNavigationHistory() {
    navigationHistory.value = []
}

function rollback(index) {
    iterator.value = navigationHistory.value[index]
    navigationHistory.value.splice(index)
    navigationHistory.value = [...navigationHistory.value]
}

watch(() => modal.getData(ModalId.IMAGE), (data) => {
    if (iterator.value) {
        onModalDataChange(data)
    }
})
watch(() => keyState.left, (state) => {
    if (!active.value) return
    if (state && !showHistory.value) {
        prevImage()
    }
})
watch(() => keyState.right, (state) => {
    if (!active.value) return
    if (state && !showHistory.value) {
        nextImage()
    }
})
</script>

<template>
    <Modal2 :id="ModalId.IMAGE" @show="onShow" @hide="onHide">
        <template #title>
            <div class="d-flex align-items-center">
                <div class="d-flex">
                    <wTT message="modals.image.properties_tooltip">
                        <div class="panel-btn" :class="panels.properties ? 'active' : ''"
                            @click="togglePanel('properties')">
                            <i class="bi bi-card-list"></i>
                        </div>
                    </wTT>
                    <wTT message="modals.image.similar_images_tooltip" v-if="hasSimilar">
                        <div class="panel-btn" :class="panels.similar ? 'active' : ''" @click="togglePanel('similar')">
                            <i class="bi bi-boxes"></i>
                        </div>
                    </wTT>
                    <wTT :message="isInstance ? 'modals.image.unique_properties_tooltip' : (rowKind === 'file' ? 'main.rows.file_tab' : 'main.rows.parent_file')">
                        <div class="panel-btn" :class="panels.instances ? 'active' : ''"
                            @click="togglePanel('instances')">
                            <i class="bi bi-layers"></i>
                        </div>
                    </wTT>
                    <wTT message="modals.image.history_tooltip" v-if="showHistory">
                        <div class="panel-btn" :class="panels.history ? 'active' : ''" @click="togglePanel('history')">
                            <i class="bi bi-clock-history"></i>
                        </div>
                    </wTT>
                </div>
                <div class="title-sep"></div>
                <div class="text-truncate" v-if="isInstance"><b>ID: <span class="num">{{ image?.id }}</span></b> | <span
                    class="num">{{ image?.width }} x {{ image?.height }}</span> | {{ image?.name }}</div>
                <div class="text-truncate" v-else-if="rowKind === 'file'"><b><NumText keypath="main.rows.file_title"
                    :values="{ id: image?.id ?? '' }" /></b> <template v-if="image?.width">| <span
                    class="num">{{ image?.width }} x {{ image?.height }}</span></template></div>
                <div class="text-truncate" v-else><b><NumText keypath="main.rows.subimage_title" :values="{ id: image?.id ?? '' }" /></b>
                    | <NumText keypath="main.rows.subimage_of" :values="{ id: col.fileIds()[col.slotMap.get(image?.id)] ?? '' }" /></div>
            </div>
        </template>
        <template #content>
            <InstanceData :key="rowKind" :instance-ids="currentInstanceIds" :prop-ids="allPropIds">
                <div class="d-flex h-100" v-if="image">
                    <div class="side-panel border-end" v-if="panels.properties"
                        :style="{ width: PROPERTIES_WIDTH + 'px' }">
                        <PanelBox :title="$t('modals.image.properties')" no-padding
                            @close="closePanel('properties')">
                            <ImageProperties :instance="image" :visible-properties="visibleProperties" @paint="paint"
                                @hover="onHover" @hoverEnd="onHoverEnd" />
                        </PanelBox>
                    </div>
                    <div class="center-col d-flex flex-column overflow-hidden" ref="centerElem">
                        <ImageDisplay :instance="image" :can-navigate="!showHistory && !!navIterator" />
                        <div class="dock d-flex flex-column" v-if="dockHeight > 0"
                            :style="{ height: dockHeight + 'px' }">
                            <div class="dock-panel" v-if="!isInstance && panels.instances" :style="{ height: panelHeights.instances + 'px' }">
                                <div class="dock-resize" @mousedown="e => startPanelResize('instances', e)"
                                    @dblclick="resetPanelHeight('instances')" />
                                <PanelBox :title="$t(rowKind === 'file' ? 'main.rows.file_tab' : 'main.rows.parent_file')"
                                    @close="closePanel('instances')">
                                    <template #default="{ width, height }">
                                        <LevelInfo :kind="rowKind as 'file' | 'subimage'" :image="image" :width="width"
                                            :height="height" @open="t => onModalDataChange(t)" />
                                    </template>
                                </PanelBox>
                            </div>
                            <div class="dock-panel" v-if="hasSimilar && panels.similar" :style="{ height: panelHeights.similar + 'px' }">
                                <div class="dock-resize" @mousedown="e => startPanelResize('similar', e)"
                                    @dblclick="resetPanelHeight('similar')" />
                                <PanelBox :title="$t('modals.image.similar_images')" @close="closePanel('similar')">
                                    <template #actions>
                                        <div v-if="selectedIds.length > 0" class="me-2">
                                            <SelectionStamp :selected-images-ids="selectedIds"
                                                @remove:selected="col.clearSelection()"
                                                @stamped="col.clearSelection()" />
                                        </div>
                                    </template>
                                    <template #default="{ width, height }">
                                        <Similarity :image="image" :width="width" :height="height"
                                            :visible-properties="visibleProperties" :preview="preview"
                                            @update:instances="ids => similarIds = ids" @open="openSimilar" />
                                    </template>
                                </PanelBox>
                            </div>
                            <div class="dock-panel" v-if="isInstance && panels.instances" :style="{ height: panelHeights.instances + 'px' }">
                                <div class="dock-resize" @mousedown="e => startPanelResize('instances', e)"
                                    @dblclick="resetPanelHeight('instances')" />
                                <PanelBox :title="$t('modals.image.unique_properties')"
                                    @close="closePanel('instances')">
                                    <template #default="{ width, height }">
                                        <Instances :image="image" :width="width" :height="height" />
                                    </template>
                                </PanelBox>
                            </div>
                        </div>
                    </div>
                    <div class="side-panel border-start" v-if="showHistoryPanel"
                        :style="{ width: HISTORY_WIDTH + 'px' }">
                        <PanelBox :title="$t('modals.image.history')" no-padding @close="closePanel('history')">
                            <div class="history text-center" ref="historyElem">
                                <div v-for="it, index in navigationHistory" class="bordered">
                                    <LevelScope :kind="kindOf(it)" :key="kindOf(it)">
                                        <CenteredImage :instance-id="idOf(it)" :width="100" :height="100"
                                            @click="rollback(index)" />
                                    </LevelScope>
                                </div>
                            </div>
                        </PanelBox>
                    </div>
                </div>
            </InstanceData>
        </template>
    </Modal2>
</template>

<style scoped>
.panel-btn {
    padding: 0 6px;
    line-height: 22px;
    border-radius: 3px;
    cursor: pointer;
    color: var(--text-secondary);
}

.panel-btn:hover {
    background-color: var(--bg-tertiary);
    color: var(--text-primary);
}

.panel-btn.active {
    background-color: var(--bg-tertiary);
    color: var(--text-primary);
}

.title-sep {
    border-left: 1px solid var(--border-color);
    height: 18px;
    margin: 0 8px;
}

.center-col {
    flex: 1 1 0;
    min-width: 0;
    min-height: 0;
}

.side-panel {
    height: 100%;
    flex-shrink: 0;
    overflow: hidden;
}

.dock {
    border-top: 1px solid var(--border-color);
    min-height: 0;
}

/* Drag handle over a bottom panel's top border: resizes that panel. */
.dock-resize {
    position: absolute;
    top: -4px;
    left: 0;
    right: 0;
    height: 8px;
    cursor: row-resize;
    z-index: 5;
}

.dock-resize:hover {
    background-color: var(--border-color);
}

.dock-panel {
    position: relative;
    flex: 0 0 auto;
    min-height: 0;
}

.dock-panel+.dock-panel {
    border-top: 1px solid var(--border-color);
}

.history {
    background-color: var(--tab-grey);
    height: 100%;
    overflow-y: auto;
    padding: 10px 12px;
}

.bordered {
    border: 1px solid var(--border-color);
    background-color: white;
    width: 102px;
    height: 102px;
    margin-bottom: 10px;
}
</style>
