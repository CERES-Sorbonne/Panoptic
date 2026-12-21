<script setup lang="ts">
import { useRowColumnStore, useRowEntryStore } from '@/data/composables/useRows'
import { computed, inject, shallowRef } from 'vue'
import SelectCircle from '@/components/inputs/SelectCircle.vue'
import wTT from '../../tooltips/withToolTip.vue'
import { ImageIterator } from '@/core/GroupManager'
import { ModalId, Property } from '@/data/models'
import { usePanopticStore } from '@/data/stores/panopticStore'
import Zoomable from '@/components/Zoomable.vue'
import MosaicImage from '@/components/images/MosaicImage.vue'
import InstanceImage from '@/components/images/InstanceImage.vue'
import { imageCoverKey } from '@/components/images/instanceView'
import type { GroupViewMode } from '@/components/scrollers/types'
import TreePropertyInput from './TreePropertyInput.vue'
import TreeCellView from './TreeCellView.vue'
import { emptyInstanceEntry } from '@/data/stores/instanceStore'
import { useDataStore } from '@/data/stores/dataStore'
import { cellEditingKey, openPropertiesOf, useCellEditing } from '../cellEditing'
import { cellPointedKey } from '../cellHover'
const rowEntries = useRowEntryStore()

const panoptic = usePanopticStore()
const store = useRowColumnStore()
const data = useDataStore()

const props = defineProps({
    image: { type: ImageIterator, required: true },
    size: { type: Number, default: 100 },
    // Optional per-cell width (defaults to `size`). The scroller hands out 1px-wider
    // widths to some cells so a line fills its full width; height stays driven by `size`.
    width: { type: Number, default: undefined },
    groupId: Number,
    hideProperties: Boolean,
    constraintWidth: Boolean,
    noBorder: Boolean,
    properties: Array<Property>,
    selected: Boolean,
    selectedPreview: Boolean,
    // A pile (card of a card level): how it shows its images. Missing or single = its cover.
    mosaic: { type: String as () => GroupViewMode, default: undefined },
    // A pile of a card level: its key property, shown with the pile's size in a row above the image.
    headerProperty: { type: Object as () => Property, default: undefined },
})

const emits = defineEmits(['resize', 'update:selected'])

// Cell width: the scroller-provided width when set, otherwise a square `size` cell.
const w = computed(() => props.width ?? props.size)
// Cover mode: the image fills the whole container (w + 2, the ring's columns included).
const coverMode = inject(imageCoverKey, () => false)

// ── RESOLVE INSTANCE ID FROM SLOT ───────────────────────────────────────────
const instanceId = computed(() => store.instanceIds()[props.image.slot])

// Reactive per-instance property values (for TreePropertyInput).
// FIX 1: Provide a structural fallback value (-1) to keep the type checks happy before data streams in
const inst = computed(() => {
    const id = instanceId.value
    if (id === undefined || isNaN(id)) {
        return emptyInstanceEntry(-1)
    }
    return rowEntries.instanceData[id] ?? emptyInstanceEntry(id)
})

const isSelected = computed(() => props.selected ?? false)

const hideImg = inject('hideImg')

// Property rows are drawn read-only (TreeCellView); the scroller says which of them have their
// editor open (TreePropertyInput) and which one is under the pointer. Outside a TreeScroller the
// card keeps its own state, so it still edits.
const cells = inject(cellEditingKey, null) ?? useCellEditing()
const pointed = inject(cellPointedKey, null) ?? shallowRef(null)

// This card's open properties. Every card on screen re-evaluates when a cell opens or closes:
// handing back the previous array while nothing changed for this card keeps it from re-rendering.
const openIds = computed<number[]>(previous => {
    const id = instanceId.value
    if (id === undefined) return []
    return openPropertiesOf(cells.open.value, id, props.image.groupId, previous)
})

// A number, not the key: only the card under the pointer, and the one it left, see it change.
const pointedId = computed(() => {
    const p = pointed.value
    if (!p || p.instanceId !== instanceId.value || p.groupId !== props.image.groupId) return undefined
    return p.propertyId
})

function openCell(property: Property) {
    cells.openCell({ instanceId: inst.value.id, groupId: props.image.groupId, propertyId: property.id })
}

const score = computed(() => {
    const group = props.image.group
    if (!group.scores || instanceId.value === undefined) return undefined
    return group.scores.valueIndex[instanceId.value]
})
</script>

<template>
    <div class="full-container" :class="[!props.noBorder ? 'img-border' : '', isSelected ? 'selected' : '']"
        :style="`width: ${w + 2}px;`">
        <div v-if="props.headerProperty && instanceId !== undefined" class="pile-header">
            <div class="pile-value">
                <TreeCellView :property="props.headerProperty" :instance="inst" :group-id="props.image.groupId"
                    :pointed="pointedId === props.headerProperty.id" :readonly="true" />
            </div>
            <wTT message="main.view.instances_tooltip" :click="false">
                <span class="pile-count num">{{ props.image.slots?.length ?? 1 }}</span>
            </wTT>
        </div>

        <Zoomable v-if="!hideImg && instanceId !== undefined" :image="inst">
            <div class="img-container" :class="{ 'below-header': props.headerProperty }" :style="`width: ${w + 2}px; height: ${props.size}px;`"
                @click="panoptic.showModal(ModalId.IMAGE, props.image)">
                <div v-if="score != undefined" class="simi-ratio num">{{ score.toFixed(2) }}</div>
                <MosaicImage v-if="props.mosaic && props.mosaic !== 'single' && props.image.slots?.length > 1"
                    :slots="props.image.slots" :mode="props.mosaic" :width="coverMode() ? w + 2 : w" :height="props.size"
                    style="position: absolute; top: 0" />
                <InstanceImage v-else :instance-id="instanceId" :width="coverMode() ? w + 2 : w" :height="props.size"
                    style="position: absolute; top: 0" />

                <!-- overlay follows the container instead of being sized in px, so it can
                     never exceed the clipped (and rounded) image area.
                     Shown on CSS :hover, not a mouseenter flag: the scroller recycles cells to
                     other lines when it rebuilds (e.g. during an import), and a flag set on the
                     cell under the cursor then shows up on whatever image the cell moved to. -->
                <div class="box-shadow" :class="{ 'hover-only': !isSelected }" />
                <SelectCircle :model-value="isSelected" :class="{ 'hover-only': !isSelected }"
                    @update:model-value="v => emits('update:selected', v)" class="select" :light-mode="true" />
            </div>
        </Zoomable>

        <!-- Spinner only while the instance base is still streaming; once loaded an
             unresolved slot means an empty group, so render nothing instead. -->
        <div v-else-if="!hideImg && !data.isLoaded"
            class="d-flex align-items-center justify-content-center bg-light text-muted border border-secondary-subtle"
            :style="`width: ${w + 2}px; height: ${props.size}px;`">
            <div class="spinner-border spinner-border-sm text-secondary" role="status"></div>
        </div>

        <!-- Absolutely-positioned wrapper: keeps the tooltip trigger span out of normal
             flow so it doesn't add an empty line box (which would overflow the row). -->
        <div v-if="!props.headerProperty && props.image.slots?.length > 1" class="image-count-wrap">
            <wTT message="main.view.instances_tooltip" :click="false">
                <div class="image-count num">{{ props.image.slots.length }}</div>
            </wTT>
        </div>

        <div class="prop-container" v-if="props.properties.length && !props.hideProperties && instanceId !== undefined">
            <template v-for="property in props.properties" :key="property.id">
                <TreePropertyInput v-if="openIds.includes(property.id)" :open="true"
                    :group-id="props.image.groupId" :property="property" :instance="inst"
                    @close="cells.closeCell" @tab="cells.tab" />
                <TreeCellView v-else :property="property" :instance="inst" :group-id="props.image.groupId"
                    :pointed="pointedId === property.id" @open="openCell(property)" />
            </template>
        </div>

        <div v-if="props.selectedPreview" class="w-100 h-100"
            style="position: absolute; top: 0; left: 0; background-color: rgba(0, 0, 255, 0.127);" />
    </div>
</template>
<style scoped>
/* Pile header: the card level's value, the pile's size on the right. Height = PILE_HEADER_SIZE. */
.pile-header {
    display: flex;
    align-items: center;
    height: 26px;
    font-size: 12px;
    border-bottom: 1px solid var(--border-color);
}

.pile-value {
    flex: 1 1 auto;
    min-width: 0;
    overflow: hidden;
}

.pile-count {
    padding: 0 6px;
    color: var(--text-secondary, #6b7280);
    white-space: nowrap;
}

.image-count-wrap {
    position: absolute;
    top: 0;
    right: 0;
    z-index: 100;
}

/* Count / score chips: dark pills that read on any image, as on the cluster cards. */
.image-count {
    padding: 1px 5px;
    background: rgba(0, 0, 0, 0.55);
    color: #fff;
    font-size: 10px;
    line-height: 13px;
    margin: 4px;
    border-radius: 999px;
    white-space: nowrap;
}

.simi-ratio {
    position: absolute;
    bottom: 0;
    right: 0;
    padding: 1px 5px;
    background: rgba(0, 0, 0, 0.55);
    color: #fff;
    font-size: 10px;
    line-height: 13px;
    margin: 4px;
    border-radius: 999px;
    z-index: 100;
}

/* Photo card, same shape as the cluster view's card: rounded box clipping the image, a
   surface behind it, and the ring drawn on top as an inset overlay (see .img-border). */
.full-container {
    position: relative;
    display: flex;
    flex-direction: column;
    /* No surface of its own: the property rows show the view's background through. */
    background-color: transparent;
    /* Same radius as the ring: a smaller one lets the image show outside the ring's corners. */
    border-radius: 4px;
    overflow: hidden;
    /* No margin here: the line comps apply me-2/mb-2, which is the GAP the scroller budgets
       for (treeLines.fillWidths). A margin of our own would be spent twice, overflow the
       line, and get taken back out of the cards by flex-shrink. */
    /* The cell width is computed to the pixel by the scroller: never let flex resize it.
       min-width:0 also drops the automatic min-content floor — without it a card could not
       shrink below the intrinsic width of whatever input its property rows render, so
       focusing a row (span -> <input>) visibly widened the card. */
    flex: 0 0 auto;
    min-width: 0;
    /* A row changing (an editor opening, a value arriving, hover buttons mounting) is laid out and
       repainted within this card rather than checked against the whole line. Clipping costs nothing:
       overflow is already hidden, the ring/overlays/count chip are all inset, and every popup and
       tooltip a row opens is teleported to the body. No size containment: the height comes from
       the property rows. */
    contain: layout paint style;
}

/* Ring as an inset overlay rather than a real border: it stays inside the cell's own width
   (no bleed into the neighbour, and the cell keeps the size the scroller computed) and paints
   above the image and its hover overlays, so the top edge stays visible. */
.img-border::after {
    content: '';
    position: absolute;
    inset: 0;
    border: 1px solid var(--border-color);
    border-radius: 4px;
    pointer-events: none;
    z-index: 4;
}

/* Selected cell: the ring itself turns primary, instead of adding a second outline. */
/* Above everything the card contains — the property rows sit at z-index 5 so their hover
   frames and full-bleed colour fills would otherwise cut across the selection ring. */
.img-border.selected::after {
    border: 2px solid var(--primary, #4f46e5);
    z-index: 10;
}

.img-container {
    position: relative;
    margin: auto;
    padding: auto;
    cursor: pointer;
    background-color: var(--bg-subtle, #f3f4f6);
    overflow: hidden;
    /* The image is the card's top edge and spans its full width, under the ring. 1px rounder than
       the ring (4px), so its corners end beneath the ring and no image pixel shows outside it. */
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
}

/* Below a pile header the image is not the card's top edge: square corners. */
.img-container.below-header {
    border-top-left-radius: 0;
    border-top-right-radius: 0;
}

.prop-container {
    width: 100%;
    box-sizing: border-box;
    /* No inset: the property rows run the full width of the card and paint over its edge ring
       (.img-border::after) rather than tucking inside it. */
    /* border-top: 1px solid var(--border-color); */
    /* padding: 4px; */
    padding-top: 0px;
    padding-bottom: 0px;
    font-size: 12px;
}

/* The bottom row is the card's bottom edge: follow the card ring's corners (4px, minus the
   1px ring itself) instead of running square into them. Covers the row's surface, its
   hover/focus overlay and any full-bleed fill (the colour chip). */
.prop-container :deep(> :last-child.tree-cell),
.prop-container :deep(> :last-child.tree-cell::after),
.prop-container> :last-child :deep(.tree-cell),
.prop-container> :last-child :deep(.tree-cell::after),
.prop-container> :last-child :deep(.chip) {
    border-bottom-left-radius: 3px;
    border-bottom-right-radius: 3px;
}

.select {
    position: absolute;
    top: 0;
    left: 5px;
}

.img-container:not(:hover) .hover-only {
    visibility: hidden;
}

.box-shadow {
    position: absolute;
    /* the container spans the card's full width (w + 2) while the image inside is only w wide,
       so a full-bleed overlay tints the ring's own pixel columns: stay 1px in */
    inset: 1px;
    pointer-events: none;
}

.box-shadow::after {
    content: '';
    position: absolute;
    inset: 0;
    -webkit-box-shadow: inset 0px 24px 25px -20px rgba(0, 0, 0, 0.3);
    -moz-box-shadow: inset 0px 24px 25px -20px rgba(0, 0, 0, 0.3);
    box-shadow: inset 0px 50px 30px -30px rgba(0, 0, 0, 0.5);
    overflow: hidden;
}
</style>
