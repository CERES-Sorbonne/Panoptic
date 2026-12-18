<script setup lang="ts">
// Tag property row of a tree cell. The tag picker itself is the shared TagInput (tag creation,
// linking, colours — far more than a row shell should own); this owns only the cell side: the
// badges while reading, and the popup the picker opens in.
//
// It does NOT go through CellTagInput/Dropdown: that pair places the popup as a generic dropdown
// (below the button, nudged by a magic offset), whereas a tree cell's editor must be parked ON
// the cell it edits — same placement as the text editor, see cellPopup.ts.
import { nextTick, onBeforeUnmount, ref } from 'vue'
import TreeCellFrame from './TreeCellFrame.vue'
import PropertyIcon from '@/components/properties/PropertyIcon.vue'
import TagBadge from '@/components/tagtree/TagBadge.vue'
import TagInput from '@/components/property_inputs/TagInput.vue'
import { useCellPopup } from './cellPopup'
import { Property, PropertyType } from '@/data/models'
import { useDataStore } from '@/data/stores/dataStore'
import type { InstanceIdsSource } from '@/data/stores/tagRecommendationStore'

const data = useDataStore()

const props = defineProps<{
    modelValue?: any
    property: Property
    instanceId: number
    // Single-tag behaviour even for a multi-tag property (group-level editing in the cluster view).
    forceMono?: boolean
    // images to recommend tags for, when they are more than instanceId (a cluster)
    recommendIds?: InstanceIdsSource
}>()

const emits = defineEmits(['update:modelValue', 'focus', 'blur', 'tab'])

const frame = ref(null)
const contentElem = ref(null)
const inputElem = ref(null)
const editing = ref(false)
// The user's working selection while the popup is open — see updateValue: the committed value
// only lands on close, and props.modelValue must not overwrite this mid-edit.
const localValue = ref<number[]>([])

const { popup, popupElem, place, setWidth, fit, watchViewport, stopWatch } = useCellPopup(frame)

// The picker is a menu, not text: it has no natural width to grow to, so it takes one fixed
// width (the cell's, when that is already wider) and keeps it for the whole edit — a picker that
// resized as the search filtered its list would be unusable.
const PICKER_WIDTH = 200
// Nudge for the picker alone — the text editor keeps sitting exactly on its cell. Only the BOX
// moves: the offset is given back to the icon and to the header's indent, so the icon and the
// first badge stay on the pixels the cell put them on, and the horizontal part is given back as
// width so the right edge stays on the cell's — x reads as an overhang, not as a shift.
// x < 0 reaches past the cell's left edge, y > 0 drops the picker below the cell's top.
const OFFSET = { x: -4, y: -2 }

const tags = () => (props.modelValue ?? []) as number[]

// the row's hover tooltip: every tag, including those the cell cuts off
const tagNames = () => tags().map(id => data.tags[id]?.value).filter(Boolean).join(', ')

// Mono when the property is single-tag, or when the caller forces it: a pick replaces the value
// and closes, as in CellTagInput.
const isMono = () => props.forceMono || props.property.type == PropertyType.tag

async function focus() {
    if (editing.value) return
    // a copy: the picker edits localValue in place, and props.modelValue must survive a cancel
    localValue.value = [...(props.modelValue ?? [])]
    editing.value = true
    place()
    setWidth(PICKER_WIDTH, PICKER_WIDTH)
    popup.value.left += OFFSET.x
    popup.value.top += OFFSET.y
    popup.value.width -= OFFSET.x
    // absolutely positioned, so it is placed from the box's own corner and the content's padding
    // never reaches it: it pays the shift back itself
    popup.value.icon.left -= OFFSET.x
    popup.value.icon.top -= OFFSET.y
    emits('focus')
    await nextTick()
    inputElem.value?.focus()
    fit(contentElem.value)
    watchViewport(close)
    window.addEventListener('keydown', onKeyDown, true)
}

// Escape discards: the selection only ever lived in localValue, so closing without emitting is
// the whole of the cancel. Listened for on the window rather than on the popup — parts of the
// picker (the tag menu) teleport out of it, and a key pressed there would never reach it.
function onKeyDown(e: KeyboardEvent) {
    if (e.key != 'Escape') return
    e.stopPropagation()
    close(false)
}

// Order-insensitive: the picker rebuilds the list on every pick, so a value that came back to the
// same set of tags is not a change.
function sameTags(a: number[], b: number[]) {
    if (a.length != b.length) return false
    const set = new Set(a)
    return b.every(id => set.has(id))
}

function close(commit = true) {
    if (!editing.value) return
    editing.value = false
    stopWatch()
    window.removeEventListener('keydown', onKeyDown, true)
    // Only a real change is committed: merely opening and closing the picker must not write the
    // cell (an empty cell would be sent an empty value, which still counts as an edit downstream).
    if (commit && !sameTags(localValue.value, props.modelValue ?? [])) {
        emits('update:modelValue', localValue.value)
    }
    emits('blur')
}

function onClick() {
    // the row toggles: a second click on it (or on its icon) closes the picker again
    if (editing.value) return close()
    focus()
}

function updateValue(value: number[]) {
    localValue.value = value
    if (isMono()) return close()
    // the list grows and shrinks with the selection, so the popup has to be re-fitted
    nextTick(() => fit(contentElem.value))
}

function onTab() {
    emits('tab')
    close()
}

onBeforeUnmount(() => window.removeEventListener('keydown', onKeyDown, true))

defineExpose({ focus })
</script>

<template>
    <TreeCellFrame ref="frame" :type="props.property.type" :active="editing" :empty="!tags().length"
        :tooltip="tagNames()" @click="onClick" @icon-click="onClick">
        <!-- title="": the row's tooltip already lists the tags, the badge's own native one would
             pop up on top of it -->
        <div class="badges">
            <TagBadge v-for="id in tags()" :key="id" :id="id" class="me-1" title="" />
        </div>
    </TreeCellFrame>

    <Teleport to="body">
        <div v-if="editing" ref="popupElem" class="cell-popup tag-popup"
            :style="{ ...popup.text, top: popup.top + 'px', left: popup.left + 'px', width: (popup.width + popup.scrollbar) + 'px', maxHeight: popup.maxHeight ? popup.maxHeight + 'px' : undefined }">
            <!-- Same icon, same toggle: it closes the picker it opened. mousedown.prevent so the
                 close is this click's doing rather than the focus loss it would cause first. -->
            <div class="popup-icon" @mousedown.prevent @click="close()"
                :style="{ top: popup.icon.top + 'px', left: popup.icon.left + 'px', width: popup.icon.width + 'px', height: popup.icon.height + 'px', fontSize: popup.icon.fontSize }">
                <PropertyIcon :type="props.property.type" />
            </div>
            <!-- Full width, not inset to the value box: the picker's tinted header is a surface,
                 and a surface must run under the icon column too, exactly as the cell's colour
                 fill does. Its CONTENT keeps the cell's alignment, via --cell-indent / --cell-pad-top. -->
            <div ref="contentElem" class="tag-content"
                :style="{ '--cell-indent': (popup.contentLeft - OFFSET.x) + 'px', '--cell-pad-top': (popup.padTop - OFFSET.y) + 'px' }">
                <TagInput ref="inputElem" :property="props.property" :model-value="localValue"
                    :instance-id="props.instanceId" :can-create="true" :can-customize="true" :auto-focus="true"
                    :force-mono="props.forceMono" :recommend-ids="props.recommendIds" @update:model-value="updateValue" @tab="onTab" />
            </div>
        </div>
    </Teleport>
</template>

<style scoped>
.tag-popup {
    box-shadow: 0 8px 24px rgba(0, 123, 255, 0.18), 0 2px 8px rgba(0, 0, 0, 0.16);
    border-radius: 5px;
    overflow: hidden auto;
}

.tag-content :deep(.selection),
.tag-content :deep(.search-row) {
    padding-left: var(--cell-indent);
}

.tag-content :deep(.selection) {
    padding-top: var(--cell-pad-top);
}

.tag-content :deep(.tag-list) {
    padding: 2px 4px 8px;
}

.tag-content {
    width: 100%;
    padding-bottom: 6px;
    padding-left: 0px;
}

.badges {
    display: flex;
    align-items: center;
    overflow: hidden;
    white-space: nowrap;
}
</style>
