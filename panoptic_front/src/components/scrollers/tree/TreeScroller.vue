<script setup lang="ts">
import { useRowColumnStore, useRowEntryStore } from '@/data/composables/useRows'
import { ref, nextTick, onMounted, watch, computed, shallowRef, provide, getCurrentInstance } from 'vue';
import ImageLineVue from './ImageLine.vue';
import PileLine from './PileLine.vue';
import GroupLineVue from './GroupLine.vue';
import { Group, SelectedImages } from '@/core/GroupManager'
import type { GroupInspector } from '@/core/group/inspector'
import { keyState } from '@/data/composables/keyState';
import { Property, ContentScores, PropertyMode, ModalId } from '@/data/models';
import { GroupLine, ImageLine } from '@/components/scrollers/types';
import {
    GROUP_LINE_SIZE, TreeGeometry, type TreeLineParams, leafLine, lineFirstSlots, treeCellWalk, treeLinesBuiltKey, treeSource, cardViewKey } from './treeLines';
import { usePanopticStore } from '@/data/stores/panopticStore';
import InstanceData from '@/components/data/InstanceData.vue';
import VirtualScroller from '@/components/scrollers/virtual/VirtualScroller.vue';
import { ScrollLayout, lineKey } from '@/components/scrollers/virtual/scrollLayout';
import type { LineRef } from '@/components/scrollers/virtual/scrollLayout';
import type { ViewRange } from '@/components/scrollers/virtual/virtualView';
import CellHoverTip from '@/components/scrollers/CellHoverTip.vue';
import { cellEditingKey, CellKey, useCellEditing } from '@/components/scrollers/cellEditing';
import { cellPointedKey, useCellHover } from '@/components/scrollers/cellHover';
import { adjacentCellIn, revealOffset } from '@/components/scrollers/cellNavigation';
import { useDataStore } from '@/data/stores/dataStore';
import { cellFullText } from './cellDisplay';
import { pileSlots } from '@/core/piles';
import { mosaicSlotCount } from '@/components/scrollers/types';

const panoptic = usePanopticStore()
const columnStore = useRowColumnStore()

const props = defineProps<{
    imageSize: number,
    height: number,
    width: number,
    manager: GroupInspector,
    properties: Property[],
    hideOptions?: boolean,
    contentScores?: ContentScores,
    hideIfModal?: boolean
    preview?: SelectedImages
    // Group headers stick to the top while their group is scrolled through (default). Off: they
    // scroll away with their group, as plain lines.
    sticky?: boolean
    // No longer read: Tab between cells walks this scroller's own lines (see navigateCell) instead
    // of inputStore's registry, which this key used to namespace. Kept so callers need no change.
    inputKey: string
}>()

const sticky = computed(() => props.sticky ?? true)

// ── Indent borders (non-sticky only) ─────────────────────────────────────────
// Without sticky headers, each line draws one column per ancestor on its left: a click goes back
// to that group's top, a hover lights that group's columns. Lit by one CSS rule written here, not a
// prop handed to every line (a hover would re-render every line on screen). Scoped to this scroller.
const hoverGroupBorder = ref(-1)
const borderScope = 'tree-' + getCurrentInstance()!.uid
const hoverBorderCss = computed(() => sticky.value || hoverGroupBorder.value < 0 ? '' :
    `.vscroller[data-border-scope="${borderScope}"] [data-border-group="${hoverGroupBorder.value}"] { border-left-color: blue; }`)

// A new array is a changed prop for the line: the same one is handed back while the chain is the
// same, so a rebuild does not re-render every line on screen for its borders.
const parentsCache = new Map<string, number[]>()

function getParents(group: Group | undefined) {
    const ids: number[] = []
    const seen = new Set<number>()
    let current = group?.parent
    while (current != undefined && !seen.has(current.id)) {
        seen.add(current.id)
        ids.unshift(current.id)
        current = current.parent
    }
    return ids
}

function cachedChain(key: string, ids: number[]): number[] {
    const old = parentsCache.get(key)
    if (old && old.length === ids.length && old.every((v, i) => v === ids[i])) return old
    if (parentsCache.size > 2000) parentsCache.clear()
    parentsCache.set(key, ids)
    return ids
}

function groupLineParents(group: Group): number[] | undefined {
    return sticky.value ? undefined : cachedChain('g' + group?.id, getParents(group))
}

function imageLineParents(groupId: number): number[] | undefined {
    return sticky.value ? undefined : cachedChain('l' + groupId, [...getParents(props.manager.result.index[groupId]), groupId])
}

const emit = defineEmits(['reco'])

// Selection namespace for descendant cells (defaults to 'global'). Sourced from
// the manager so there is a single source of truth per scroller.
provide('selectNamespace', computed(() => props.manager?.selectionNamespace ?? 'global'))
// How the piles of a card level show their images (PileLine).
provide(cardViewKey, computed(() => props.manager?.cardLevel?.view ?? 'single'))

// Trim off the width prop: the vertical scrollbar (15) + 2px so cells don't touch it.
const WIDTH_OFFSET = 17

// The `width` prop is the box this scroller occupies; its scrollbar (plus a small margin) eats
// WIDTH_OFFSET px off the usable content width. No ResizeObserver: the prop is the single source of
// truth, and every per-cell size is precomputed here (never inside the line comps).
const contentWidth = computed(() => Math.max(0, props.width - WIDTH_OFFSET))

const visiblePropertiesNb = computed(() => props.properties.length)
// The card level's property, drawn as a header on each pile (value + count). The header owns the
// value, so it is left out of the rows below.
const pileHeaderProperty = computed<Property | undefined>(() => {
    props.manager?.result
    const level = props.manager?.cardLevel
    if (!level) return undefined
    return useDataStore().properties[level.propertyId]
})
const visiblePropertiesCluster = computed(() => props.properties.filter(p => p.mode == PropertyMode.content && p.id !== pileHeaderProperty.value?.id))
const visiblePropertiesClusterNb = computed(() => visiblePropertiesCluster.value.length)

// ── Layout ──────────────────────────────────────────────────────────────────
// The tree is handed to the VirtualScroller as it is (treeSource): a leaf's line count is a
// division, and a line object is only made for the lines on screen (lineItem). Nothing here is
// built per image or per line of the whole tree.
function lineParams(): TreeLineParams {
    return {
        contentWidth: contentWidth.value,
        imageSize: props.imageSize,
        propertyCount: visiblePropertiesNb.value,
        pilePropertyCount: visiblePropertiesClusterNb.value,
        pileHeader: !!pileHeaderProperty.value,
        indent: !sticky.value,
    }
}
const geometry = new TreeGeometry(lineParams())
const layout = new ScrollLayout(treeSource(() => props.manager.result, geometry))
const vs = ref<InstanceType<typeof VirtualScroller>>()

// Bumped each time the tree is read again; the line components re-check their iterators on it
// (see treeLinesBuiltKey).
const linesBuilt = shallowRef(0)
provide(treeLinesBuiltKey, linesBuilt)

// The line objects handed to the line components, by line key: handed back while they come out
// the same, so a line component whose line did not change is not re-rendered. Only lines that were
// on screen are here; the map is emptied when it grows past what a screen ever shows.
const items = new Map<string, GroupLine | ImageLine>()
function remember<T extends GroupLine | ImageLine>(key: string, item: T): T {
    if (items.size > 2000 && !items.has(key)) items.clear()
    items.set(key, item)
    return item
}

function groupItem(line: LineRef): GroupLine | undefined {
    const group = props.manager.result.index[line.node]
    if (!group) return undefined
    const key = lineKey(line)
    const old = items.get(key) as GroupLine | undefined
    // GroupManager rebuilds the tree with new Group objects: a line holding the old one is stale.
    if (old && old.data === group && old.depth === group.depth) return old
    return remember(key, { id: group.id, type: 'group', data: group, depth: group.depth, size: GROUP_LINE_SIZE, nbClusters: 10 })
}

function imageItem(line: LineRef): ImageLine | undefined {
    const key = lineKey(line)
    const item = leafLine(props.manager.result, line.node, line.index, geometry, items.get(key) as ImageLine | undefined)
    return item && remember(key, item)
}

// What the layout was last read from: a version bump with the same tree (an open/close, already
// applied by openGroup/closeGroup) needs no rebuild, only a refresh.
let builtResult: unknown
let builtRev = -1
let builtVersion = -1

/**
 * Reads the tree again. A new tree (another result, or a structural change: `rev`) is rebuilt;
 * the same tree is refreshed — open states, line counts and sizes, O(groups) either way.
 */
function computeLines(force = true) {
    const result = props.manager.result
    geometry.setParams(lineParams())
    if (force || result !== builtResult || result.rev !== builtRev) layout.rebuild()
    else layout.refresh()
    builtResult = result
    builtRev = result.rev
    builtVersion = props.manager.version.value
    linesBuilt.value++
    // Group lines hold their Group object, and a leaf's lines their counts: let every mounted line
    // check its item (unchanged ones come back the same, and their component is not re-rendered).
    vs.value?.relayout({ rerender: true })
}

function clear() {
    items.clear()
    builtResult = undefined
    layout.clear()
    vs.value?.relayout({ rerender: true })
}

// The line toggled (or its children) bumped the version before emitting: apply it to the layout
// right away — only those groups, O(depth · log siblings) each — and stamp the version so the
// version watcher has nothing left to do.
function onToggled(groupIds: number | number[]) {
    const ids = Array.isArray(groupIds) ? groupIds : [groupIds]
    const result = props.manager.result
    if (result !== builtResult || result.rev !== builtRev) return computeLines(false)
    for (const id of ids) layout.refreshNode(id)
    builtVersion = props.manager.version.value
    vs.value?.relayout()
}

// To the group's top: its header where it sticks, below its ancestors', and its first line right
// under it (VirtualView.scrollTo).
function scrollTo(groupId: number) {
    vs.value?.scrollTo(groupId)
}

// Closed from its header stuck at the top: the group's lines the viewport was in are gone, so the
// view goes back to the group's own header (where it was stuck, below its parents') rather than to
// whatever now sits at the same offset.
function onGroupClosed(groupIds: number | number[]) {
    onToggled(groupIds)
    if (Array.isArray(groupIds) || !vs.value) return
    const header = { node: groupIds, index: -1 }
    if (layout.offsetOf(header) < vs.value.scrollTop() + vs.value.stuckOver(header)) vs.value.scrollTo(groupIds)
}

// ── Property cells ──────────────────────────────────────────────────────────
// The cards draw their property rows read-only (TreeCellView) and mount an editor only for the
// row being edited; which one that is lives here, per scroller. Hover on the rows is handled here
// too, once for all of them: hover-store reporting, the value tooltip, and which row gets the
// filter/copy buttons.
const data = useDataStore()
const instanceStore = useRowEntryStore()

const cells = useCellEditing({ navigate: navigateCell })
provide(cellEditingKey, cells)

const cellHover = useCellHover({
    fullText: key => {
        const property = data.properties[key.propertyId]
        if (!property) return undefined
        return cellFullText(property, instanceStore.instanceData[key.instanceId]?.properties[key.propertyId], data.tags)
    }
})
provide(cellPointedKey, cellHover.pointed)

// The cells of `propertyId` in display order (see treeCellWalk).
function cellWalk(propertyId: number) {
    const onPiles = visiblePropertiesCluster.value.some(p => p.id === propertyId)
    return treeCellWalk(props.manager.result, layout, geometry, columnStore.instanceIds(), onPiles)
}

// Tab / Shift-Tab: the same property on the next / previous image, scrolled into view first.
async function navigateCell(from: CellKey, backwards: boolean): Promise<CellKey | undefined> {
    const to = adjacentCellIn(cellWalk(from.propertyId), from, backwards)
    if (!to || to.cell.instanceId === undefined || !vs.value) return undefined
    // The stuck group headers cover the top of the viewport: the target must land below them.
    const inset = vs.value.stuckOver(to.line)
    const reveal = revealOffset(layout.offsetOf(to.line), layout.sizeOf(to.line), vs.value.scrollTop() + inset, props.height - inset)
    const offset = reveal === undefined ? undefined : reveal - inset
    if (offset !== undefined) {
        // The editor being left commits on its blur: give it that now, while its card is still
        // there — the scroll can recycle it, and the popups close on scroll anyway.
        ;(document.activeElement as HTMLElement)?.blur?.()
        vs.value.scrollToOffset(offset)
        // Open only once the scroll has landed and the target card is drawn: an editor opened
        // before would be closed by the scroll it is waiting on.
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
    }
    return { ...to.cell, propertyId: from.propertyId }
}

const hideFromModal = computed(() => props.hideIfModal && (panoptic.openModalId == ModalId.IMAGE || panoptic.openModalId == ModalId.TAG))

provide('hideImg', hideFromModal)

// ── Instance data for the lines around the viewport ──────────────────────────
// All instance IDs of the prefetch range (the mounted lines, and a viewport ahead in the scroll
// direction) are registered in one shot, so the backend is hit with a single batched request.
// The scroller holds the range while flinging, so what is flown past is not asked for.
const range = shallowRef<ViewRange | null>(null)

const windowIds = computed(() => {
    const r = range.value
    linesBuilt.value
    if (!r) return []
    const host = props.manager.result
    const colIds = columnStore.instanceIds()
    const slots: number[] = []
    const mosaicTiles = mosaicSlotCount(props.manager?.cardLevel?.view ?? 'single')
    for (const line of layout.between(r.prefetch[0], r.prefetch[1], 500)) {
        if (line.index < 0) continue
        const item = leafLine(host, line.node, line.index, geometry)
        if (!item) continue
        lineFirstSlots(host, item, slots)
        // A pile drawn as a mosaic also shows its next images: load them too.
        const pile = mosaicTiles > 1 ? host.pileIndex.get(item.groupId) : undefined
        if (pile) for (let k = item.start; k < item.start + item.count; k++)
            slots.push(...pileSlots(pile, k).slice(1, mosaicTiles))
    }
    const ids: number[] = []
    for (const slot of slots) {
        const instanceId = colIds[slot]
        if (instanceId !== undefined && !isNaN(instanceId)) ids.push(instanceId)
    }
    return ids
})
// The pile header's property is loaded too, even when it is not a visible column.
const windowPropIds = computed(() => {
    const ids = props.properties?.map(p => p.id) ?? []
    const header = pileHeaderProperty.value?.id
    if (header !== undefined && !ids.includes(header)) ids.push(header)
    return ids
})

defineExpose({
    scrollTo,
    computeLines: () => computeLines(true),
    clear
})

function updateImageSelection(data: { id: number, value: boolean }, item: ImageLine) {
    const iterator = props.manager.findImageIterator(item.groupId, data.id)
    if (iterator) props.manager.toggleImageIterator(iterator, keyState.shift)
}

function toggleGroupSelect(groupId: number) {
    // isValid, not truthiness: getGroupIterator always returns an object, so a stale line
    // pointing at a group a rebuild removed would pass `if (iterator)` and then throw.
    const iterator = props.manager.getGroupIterator(groupId)
    if (iterator.isValid) props.manager.toggleGroupIterator(iterator, keyState.shift)
}

let _triggerHandle: ReturnType<typeof setTimeout> | undefined
function triggerUpdate() {
    clearTimeout(_triggerHandle)
    // Checked when the timer fires, not now: a toggle handled in between may already cover this bump.
    _triggerHandle = setTimeout(() => {
        const result = props.manager.result
        if (result === builtResult && result.rev === builtRev && builtVersion === props.manager.version.value) return
        computeLines(false)
    }, 50)
}

onMounted(() => computeLines(true))

// The manager prop can be swapped for a brand-new instance (e.g. re-rooting the tree at a
// different group) without its `version` changing. Watch the reference itself so the scroller
// content always follows which group is being shown.
watch(() => props.manager, () => nextTick(() => computeLines(true)))

// Every line changes size: the same fraction of the top line stays at the top. A new image size
// or width also changes how many images a line holds, so what each line draws: re-render them.
function resized() {
    if (!geometry.setParams(lineParams())) return
    layout.refresh()
    vs.value?.relayout({ anchor: 'scale', rerender: true })
}

watch(() => props.imageSize, () => nextTick(resized))
watch(sticky, () => nextTick(resized))

// The visible properties only change the line height: no line is given another range, so nothing is
// re-rendered by the scroller (the cards redraw their property rows themselves). Runs before the
// render (flush 'pre'), so the taller cards are never drawn at the old positions.
watch([visiblePropertiesNb, visiblePropertiesClusterNb, pileHeaderProperty], () => {
    if (!geometry.setParams(lineParams())) return
    layout.refresh()
    vs.value?.relayout({ anchor: 'scale' })
})

// Width drives per-line/per-cell sizing — recompute when it changes, once the resize settles.
let resizeWidthHandler: ReturnType<typeof setTimeout> | undefined
watch(contentWidth, () => {
    clearTimeout(resizeWidthHandler)
    resizeWidthHandler = setTimeout(resized, 200)
})

// Re-render on result change via the version tick. Vue stops this watch automatically on unmount.
watch(() => props.manager.version.value, triggerUpdate)

</script>

<template>
    <InstanceData :instance-ids="windowIds" :prop-ids="windowPropIds">
        <VirtualScroller ref="vs" :layout="layout" :height="props.height" :overscan="300" :sticky="sticky"
            :data-border-scope="borderScope" v-on="cellHover.listeners" @range="r => range = r">
            <!-- Group headers stick to the top while their group is scrolled through, stacked: the
                 groups at the top stay named, from the root down. -->
            <template #default="{ line }">
                <!-- The wrapper is what sticks (see .tree-group-sticky). -->
                <div v-if="line.index < 0" :class="{ 'tree-group-sticky': sticky }">
                    <GroupLineVue v-if="groupItem(line)" class="tree-group-header" :item="groupItem(line)!"
                        :parent-ids="groupLineParents(groupItem(line)!.data)"
                        @hover="v => hoverGroupBorder = v" @unhover="hoverGroupBorder = -1"
                        :manager="props.manager" :hide-options="props.hideOptions" :data="props.manager.result"
                        @scroll="scrollTo"
                        @group:close="onGroupClosed" @group:open="onToggled" @select="toggleGroupSelect"
                        @reco="emit('reco', $event)" />
                </div>
                <template v-else-if="imageItem(line)">
                    <ImageLineVue v-if="imageItem(line)!.type == 'images'" :image-size="imageItem(line)!.imageSize"
                        :item="imageItem(line)!" :result="props.manager.result" :properties="props.properties"
                        @update:selected-image="e => updateImageSelection(e, imageItem(line)!)"
                        :parent-ids="imageLineParents(line.node)" @scroll="scrollTo"
                        @hover="v => hoverGroupBorder = v" @unhover="hoverGroupBorder = -1" />
                    <PileLine v-else :image-size="imageItem(line)!.imageSize" :item="imageItem(line)!"
                        :result="props.manager.result" :properties="visiblePropertiesCluster" :header-property="pileHeaderProperty"
                        :content-scores="props.contentScores" :preview="props.preview"
                        @update:selected-image="e => updateImageSelection(e, imageItem(line)!)"
                        :parent-ids="imageLineParents(line.node)" @scroll="scrollTo"
                        @hover="v => hoverGroupBorder = v" @unhover="hoverGroupBorder = -1" />
                </template>
            </template>
        </VirtualScroller>
    </InstanceData>
    <CellHoverTip :tip="cellHover.tip.value" @hide="cellHover.hideTip" />
    <component :is="'style'" v-if="hoverBorderCss">{{ hoverBorderCss }}</component>
</template>

<style scoped>
/* The sticky element (the scroller makes a header slot's root sticky), and a scroll-state
   container, so the header inside knows whether it is stuck. */
.tree-group-sticky {
    container-type: scroll-state;
}

/* Opaque: stuck at the top, it covers the image lines scrolling under it, and on its way up it
   covers the stuck headers it slides over. */
.tree-group-header {
    background-color: var(--bg-primary);
}

/* Except its lead zone (its indent, caret and selection circle, --group-lead-end from GroupLine)
   while it is not stuck: nothing scrolls under a header then, only the stuck headers it slides
   over, which show through there until it sticks in place. Browsers without scroll-state queries
   keep it opaque. */
@container scroll-state(stuck: none) {
    .tree-group-header {
        background: linear-gradient(to right, transparent var(--group-lead-end, 0px), var(--bg-primary) 0);
    }
}

/* The selection circle is a disc with its check cut out: filled behind, so the check reads over
   whatever shows through the lead zone. Inside the ring, so its edge stays the icon's. */
.tree-group-header :deep(.bi-check-circle-fill::before) {
    background: radial-gradient(circle closest-side, var(--bg-primary) 85%, transparent 86%);
}
</style>
