<script setup lang="ts">

/**
 * Input to select tags as a Dropdown
 * Uses the TagInput inside the dropdown popup
 */

import Dropdown from '@/components/dropdowns/Dropdown.vue';
import TagInput from '@/components/property_inputs/TagInput.vue';
import { computed, nextTick, onMounted, ref, watch } from 'vue';
import TagBadge from '@/components/tagtree/TagBadge.vue';
import { Property, PropertyType } from '@/data/models';
import { useDataStore } from '@/data/stores/dataStore';
import type { InstanceIdsSource } from '@/data/stores/tagRecommendationStore';

const data = useDataStore()

const props = defineProps<{
    property: Property
    modelValue?: number[]
    excluded?: number[]
    canCreate?: boolean
    canCustomize?: boolean
    canLink?: boolean
    canDelete?: boolean
    autoFocus?: boolean
    noWrap?: boolean
    teleport?: boolean
    minHeight?: number
    width?: number
    forceMulti?: boolean
    // Force single-tag (mono) behaviour even for a multi-tag property: selecting a tag replaces
    // the value and closes the popup. Used at group level in the cluster view (one tag per group).
    forceMono?: boolean
    instanceId?: number
    recommendIds?: InstanceIdsSource
}>()

// Mono when the property is single-tag, or when the caller forces it — but forceMulti wins.
const isMono = computed(() => props.forceMono || (props.property.type == PropertyType.tag && !props.forceMulti))
const emits = defineEmits(['update:modelValue', 'hide', 'update:height', 'show', 'tab'])
defineExpose({
    getHeight,
    focus
})
const heightElem = ref(null)
const inputElem = ref(null)
const dropdownElem = ref(null)
const safeValue = computed(() => localValue.value ?? [])
const tags = computed(() => safeValue.value.map(id => data.tags[id]))

const localValue = ref(undefined)
// True while the dropdown popup is open, i.e. the user is mid-edit.
const isOpen = ref(false)

function getHeight() {
    if (heightElem.value == undefined) return 0
    return heightElem.value.clientHeight
}

async function updateValue(value, hide) {
    localValue.value = value
    updateHeight()
    if(isMono.value) {
        hide()
    }
}

async function updateHeight() {
    await nextTick()
    emits('update:height', getHeight())
}

function focus() {
    if (!dropdownElem.value) return
    dropdownElem.value.show()
}

function updateLocal() {
    // While the dropdown is open, `localValue` is the user's working selection and the
    // single source of truth — never overwrite it from `props.modelValue`. In the tree,
    // creating a tag runs `data.addTag` -> commit -> `triggerRefs()`, which re-renders the
    // virtual scroller and hands us a fresh instance object. That makes `props.modelValue`
    // change identity (same pre-edit value, new array) mid-edit, and a blind sync here would
    // snap the selection back to its pre-edit state, dropping the tag just added. Closed, we
    // sync normally so the cell reflects the confirmed value.
    if (isOpen.value) return
    localValue.value = props.modelValue
}

function onHide() {
    isOpen.value = false
    emits('hide')
    emits('update:modelValue', localValue.value)
}

function onShow() {
    // Snapshot the current committed value as the editing baseline, then stop syncing.
    localValue.value = props.modelValue
    isOpen.value = true
    emits('show')
}

function onTab(hide) {
    emits('tab')
    hide()
}

watch(() => props.width, updateHeight)
watch(() => props.modelValue, updateLocal)
onMounted(updateHeight)
onMounted(updateLocal)

</script>

<template>
    <Dropdown :auto-focus="false" @show="onShow" @hide="onHide" :teleport="props.teleport" ref="dropdownElem" :offset="-25" placement="bottom-start">
        <template #button>
            <div class="btn-class" :class="props.noWrap ? 'text-nowrap' : 'text-wrap'"
                :style="{ width: props.width ? props.width + 'px' : '100%' }" ref="heightElem">
                <span v-for="tag in tags">
                    <TagBadge v-if="tag" :id="tag.id" class="me-1" />
                </span>
                <span v-if="tags.length == 0" style="font-size: 14px;" class="text-secondary">{{ $t('none') }}</span>
            </div>
        </template>

        <template #popup="{hide}">
            <!-- no padding: the tag input's tinted header runs to the popup's edges -->
            <div class="tag-popup">
                <TagInput :property="props.property" :model-value="safeValue" :excluded="props.excluded"
                    :can-create="props.canCreate" :can-customize="props.canCustomize" :can-link="props.canLink"
                    :can-delete="props.canDelete" :auto-focus="props.autoFocus" @update:model-value="v => updateValue(v, hide)"
                    :force-multi="props.forceMulti" :force-mono="props.forceMono"
                    :instance-id="props.instanceId" :recommend-ids="props.recommendIds" @tab="onTab(hide)"
                    ref="inputElem" />
            </div>
        </template>
    </Dropdown>
</template>

<style scoped>
.btn-class {
    overflow: hidden;
    cursor: pointer;
}

/* Fills the popup, which is at least as wide as the cell: capped narrower, the tinted header
   stopped short of the popup's right edge. The popup itself only carries a faint shadow, which
   vanishes against the grid's white cells, so the outline is drawn here. */
.tag-popup {
    width: 100%;
    overflow: hidden;
    border: 1px solid var(--border-color);
    border-radius: 4px;
}
</style>