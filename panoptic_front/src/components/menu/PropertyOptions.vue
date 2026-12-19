<script setup lang="ts">
import { ModalId, Property, PropertyID, PropertyMode, PropertyType, VectorType } from '@/data/models';
import { computed, nextTick, ref, watch } from 'vue';
import PropertyIcon from '../properties/PropertyIcon.vue';
import wTT from '../tooltips/withToolTip.vue';
import TagMenu from '../tags/TagMenu.vue';
import { useProjectStore } from '@/data/stores/projectStore';
import { Filter } from '@/core/FilterManager';
import { useDataStore } from '@/data/stores/dataStore';
import { isTag, objValues } from '@/utils/utils';
import { usePanopticStore } from '@/data/stores/panopticStore';
import { Dropdowns } from '@/components/dropdowns/registry';
import { useI18n } from 'vue-i18n';
import Dropdown from '../dropdowns/Dropdown.vue';
import { TabManager } from '@/core/TabManager';
import { useHoverStore } from '@/data/stores/hoverStore';
import { MAX_RECOMMENDATION_COUNT, recommendationCount, useTagRecommendationStore } from '@/data/stores/tagRecommendationStore';

const { t } = useI18n(({ useScope: 'global' }))

const panoptic = usePanopticStore()
const project = useProjectStore()
const data = useDataStore()
const hover = useHoverStore()
const recommendation = useTagRecommendationStore()

const props = defineProps<{
    tab: TabManager
    property: Property,
    open?: boolean
}>()

// Pointing at (or editing) a cell of this property anywhere in the app lights up its row here.
const remoteHover = computed(() => hover.activeProperty === props.property.id)

const valuesOpen = ref(false)
// dropdown open: keeps the row's action icons mounted after the mouse leaves the row
const menuOpen = ref(false)
const editName = ref(false)
const localName = ref('')
const nameInput = ref<HTMLInputElement>()

const propertyVisible = computed(() => props.tab.state.visibleProperties[props.property.id] == true)

const isInFilter = computed(() => props.tab.collection.filterManager.state.filter.filters.some((f) => !f.isGroup && (f as Filter).propertyId == props.property.id))
const isInGroups = computed(() => props.tab.collection.groupState.groupBy.includes(props.property.id))
const isInSort = computed(() => props.tab.collection.sortManager.state.sortBy.includes(props.property.id))
const filterId = computed(() => {
    if (!isInFilter.value) return undefined
    return props.tab.collection.filterManager.state.filter.filters.find((f) => !f.isGroup && (f as Filter).propertyId == props.property.id).id
})
const filterManager = () => props.tab.collection.filterManager
const sha1Mode = computed(() => props.tab.getSha1Mode())

// Icons that stay visible without hover. They overlay the name, so the name reserves
// just enough room for them (19px per icon) and keeps the rest of the row.
const pinnedCount = computed(() => [isInFilter.value, isInSort.value, isInGroups.value, valuesOpen.value].filter(v => v).length)

function toggleVisible() {
    if (editName.value) return
    if (propertyVisible.value) {
        props.tab.setVisibleProperty(props.property.id, false)
    } else {
        props.tab.setVisibleProperty(props.property.id, true)
    }
}

function startRename() {
    localName.value = props.property.name
    editName.value = true
    nextTick(() => nameInput.value?.focus())
}

function cancelRename() {
    editName.value = false
}

function toggleValuesMenu() {
    if (props.property.type != PropertyType.tag && props.property.type != PropertyType.multi_tags) {
        return
    }
    valuesOpen.value = !valuesOpen.value
}

function setSort() {
    if (!isInSort.value) {
        props.tab.collection.sortManager.setSort(props.property.id)
    } else {
        props.tab.collection.sortManager.delSort(props.property.id)
    }
}

function setGroup() {
    if (!isInGroups.value) {
        props.tab.collection.setGroupOption(props.property.id)
    } else {
        props.tab.collection.delGroupOption(props.property.id)
    }
}

function deleteProperty() {
    if (confirm(t('common.properties.delete') + ': ' + props.property.name + ' ?   ' + props.property.id))
        data.deleteProperty(props.property.id)
}

async function renameProperty() {
    if (localName.value == '' || localName.value == props.property.name) {
        editName.value = false
        return
    }
    await data.updateProperty(props.property.id, localName.value)
    editName.value = false
}

function setFilter() {
    const manager = filterManager()
    if (!isInFilter.value) {
        manager.addNewFilter(props.property.id)
        Dropdowns.filter.show()
    } else {
        manager.deleteFilter(filterId.value)
        Dropdowns.filter.hide()
    }

}

const recoConfig = computed(() => recommendation.getConfig(props.property.id))
const recoAvailable = computed(() => recommendation.functions.length > 0)

function vectorTypeLabel(v: VectorType) {
    const flags = Object.keys(v.params).filter(k => k != 'model' && v.params[k] === true).join(', ')
    return `${v.id} · ${v.params.model.split('/').pop()}${flags ? ' (' + flags + ')' : ''} · `
        + t('tag_recommendation.vectors', { n: recommendation.vectorCount(v) })
}

function chooseRecoVectorType(id: number) {
    const type = recommendation.vectorTypes().find(v => v.id == id)
    if (type) recommendation.enable(props.property.id, type)
}

function toggleRecommendation() {
    if (!recoAvailable.value) return
    if (recoConfig.value) recommendation.disable(props.property.id)
    else recommendation.enable(props.property.id)
}

function setPropertyGroup(id: number) {
    data.updateProperty(props.property.id, props.property.name, id)
}

watch(() => props.property, () => {
    editName.value = false
    valuesOpen.value = false
})

</script>

<template>
    <div>
        <div class="prop-row" :class="{ selected: propertyVisible, hovered: remoteHover, 'menu-open': menuOpen }"
            @click="toggleVisible">
            <span class="prop-caret"><i class="bi bi-dot" /></span>
            <PropertyIcon :type="props.property.type" class="prop-icon" />

            <template v-if="props.open">
                <input v-if="editName" ref="nameInput" type="text" class="prop-input" v-model="localName"
                    @click.stop @keyup.enter="renameProperty" @keyup.esc="cancelRename" @blur="renameProperty" />
                <span v-else class="prop-name" :style="{ paddingRight: (pinnedCount * 19) + 'px' }">{{
                    props.property.name }}</span>

                <span v-if="props.property.mode == PropertyMode.id" class="prop-indicator">
                    <wTT :click="false" message="main.nav.properties.linked_property_tooltip">
                        <i class="bi bi-link-45deg"></i>
                    </wTT>
                </span>

                <div class="prop-actions" @click.stop>
                    <span v-if="props.property.type == PropertyType.tag || props.property.type == PropertyType.multi_tags"
                        class="prop-act" :class="{ active: valuesOpen }" @click="toggleValuesMenu">
                        <wTT v-if="valuesOpen" message="main.nav.properties.collapse_property_tooltip">
                            <i class="bi bi-chevron-down"></i>
                        </wTT>
                        <wTT v-else message="main.nav.properties.expand_property_tooltip">
                            <i class="bi bi-chevron-right"></i>
                        </wTT>
                    </span>
                    <span v-if="isTag(props.property.type)" class="prop-act"
                        @click="panoptic.showModal(ModalId.TAG, { propId: props.property.id })">
                        <wTT :click="false" message="main.nav.properties.open_tags">
                            <i class="bi bi-arrows-fullscreen"></i>
                        </wTT>
                    </span>
                    <span v-if="property.id != PropertyID.folders" class="prop-act" :class="{ active: isInFilter }"
                        @click="setFilter">
                        <wTT :click="false" message="main.menu.filters"><i class="bi bi-funnel-fill"></i></wTT>
                    </span>
                    <span class="prop-act" :class="{ active: isInSort }" @click="setSort">
                        <wTT :click="false" message="main.menu.sort.title"><i class="bi bi-sort-down"></i></wTT>
                    </span>
                    <span class="prop-act" :class="{ active: isInGroups }" @click="setGroup">
                        <wTT :click="false" message="main.menu.groupby"><i class="bi bi-collection"></i></wTT>
                    </span>
                    <Dropdown :teleport="true" placement="bottom-end" @click.prevent.stop=""
                        @show="menuOpen = true; recommendation.ensureLoaded()" @hide="menuOpen = false">
                        <template #button><span class="prop-act"><i class="bi bi-three-dots"></i></span></template>
                        <template #popup="{ hide }">
                            <div class="p-1 text-nowrap">
                                <div v-if="props.property.id >= 0" class="bb" @click="startRename(); hide();">
                                    {{ $t('main.menu.editName') }}
                                </div>
                                <div v-if="props.property.id >= 0" class="bb" @click="deleteProperty(); hide();">
                                    {{ $t("main.nav.properties.delete_property") }}
                                </div>
                                <template v-if="props.property.id >= 0 && isTag(props.property.type)">
                                    <wTT :message="recoAvailable ? '.tag_recommendation.tooltip' : '.tag_recommendation.no_plugin'" :click="false">
                                        <div class="bb" :class="{ 'text-secondary': !recoAvailable }" @click="toggleRecommendation">
                                            <i class="bi me-1" :class="recoConfig ? 'bi-check-square' : 'bi-square'" />
                                            {{ $t('tag_recommendation.toggle') }}
                                        </div>
                                    </wTT>
                                    <div v-if="recoConfig" class="d-flex align-items-center px-1 reco-count">
                                        <span class="me-2 text-secondary">{{ $t('tag_recommendation.count') }}</span>
                                        <input type="number" min="1" :max="MAX_RECOMMENDATION_COUNT"
                                            :value="recommendationCount(recoConfig)" @click.stop
                                            @change="e => recommendation.setCount(props.property.id, Number((e.target as HTMLInputElement).value))" />
                                    </div>
                                    <div v-if="recoConfig" class="d-flex align-items-center px-1 reco-vectors">
                                        <span class="me-2 text-secondary">{{ $t('tag_recommendation.vector_type') }}</span>
                                        <select :value="recoConfig.vecType.id" @click.stop @change="e => chooseRecoVectorType(Number((e.target as HTMLSelectElement).value))">
                                            <option v-for="v in recommendation.vectorTypes()" :key="v.id" :value="v.id">
                                                {{ vectorTypeLabel(v) }}
                                            </option>
                                        </select>
                                    </div>
                                </template>
                            </div>
                        </template>
                    </Dropdown>
                </div>
            </template>
        </div>
        <div v-if="props.open && valuesOpen" class="prop-values">
            <TagMenu :property="props.property" :can-create="true" :can-customize="true" :can-delete="true"
                :can-link="true" :placeholder="$t('tag_menu_hint')" />
        </div>
    </div>
</template>

<style scoped>
.prop-row {
    position: relative;
    display: flex;
    align-items: center;
    gap: 6px;
    min-height: 24px;
    padding: 0 var(--spacing-sm);
    white-space: nowrap;
    cursor: pointer;
}

.prop-row:hover,
.prop-row.menu-open {
    background-color: var(--hover-bg);
}

.prop-row.selected {
    background-color: rgba(38, 117, 191, 0.18);
}

/* A visible row already carries the blue fill, so the plain hover-bg never shows.
   Lighten the fill instead, keeping the hover feedback in the same colour family. */
.prop-row.selected:hover,
.prop-row.selected.menu-open {
    background-color: rgba(38, 117, 191, 0.10);
}

/* A dot, not a chevron: the group header's caret means open/close, and this marks the active
   row. bi-dot is drawn small inside a wide, tall glyph box — hence the large font-size and the
   zero line-height, which keep the row's height its own. */
.prop-caret {
    width: 8px;
    line-height: 0;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    font-size: 18px;
    color: var(--text-primary);
    /* the row's 6px gap either side is too much air for a glyph this small */
    margin: 0 -4px 0 -2px;
    /* hidden rather than removed: the row must not shift when it appears */
    opacity: 0;
    transition: opacity 0.15s ease;
}

/* .hovered means a cell of this property is pointed at or being edited in a scroller — the
   panel's own :hover deliberately does NOT show it, so the marker only ever answers the
   scroller. The row still gets its hover-bg, which is feedback enough for the panel itself. */
.prop-row.hovered .prop-caret {
    opacity: 1;
}

.prop-icon {
    width: 16px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    font-size: 12px;
    color: var(--text-secondary);
    /* grown rather than resized: the row keeps its geometry, so nothing after it shifts */
    transition: transform 0.15s ease, color 0.15s ease;
}

.prop-row.hovered .prop-icon {
    transform: scale(1.2);
    color: var(--text-primary);
}

.prop-name {
    flex: 1;
    min-width: 0;
    font-size: var(--font-size-xs);
    color: var(--text-primary);
    overflow: hidden;
    text-overflow: ellipsis;
}

.prop-input {
    flex: 1;
    min-width: 0;
    height: 18px;
    padding: 0 4px;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    background-color: var(--bg-primary);
    font-size: var(--font-size-xs);
    color: var(--text-primary);
}

.prop-indicator {
    display: inline-flex;
    align-items: center;
    font-size: 12px;
    color: var(--text-tertiary);
    flex-shrink: 0;
}

/* Lifted out of the flow so the name always gets the full row width: the icons are drawn on
   top of its end on hover, over the row's own background, instead of shortening it by default. */
.prop-actions {
    position: absolute;
    top: 0;
    bottom: 0;
    right: var(--spacing-sm);
    display: flex;
    align-items: center;
    gap: 1px;
    flex-shrink: 0;
    background-color: inherit;
}

.prop-act {
    width: 18px;
    height: 18px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    border-radius: var(--radius-sm);
    font-size: 12px;
    color: var(--text-tertiary);
    flex-shrink: 0;
    cursor: pointer;
    display: none;
}

/* Reveal action icons on row hover; keep active (filter/sort/group) ones pinned. */
.prop-row:hover .prop-act,
.prop-row.menu-open .prop-act,
.prop-act.active {
    display: inline-flex;
}

.prop-act.active {
    color: var(--primary);
}

.prop-act:hover {
    background-color: var(--hover-bg);
    color: var(--text-primary);
}

/* Tag values nested under the row. Same horizontal padding as the row: the counts line up
   with the row's action icons, and the list keeps the panel's full width for long tag names. */
.prop-values {
    padding: 2px var(--spacing-sm) 6px var(--spacing-sm);
}

/* TagMenu's search has no chrome of its own, since it usually sits on a tinted header. On the
   white panel that leaves a bare caret, so here it gets a field outline, flush with the badges. */
.prop-values :deep(.search-row) {
    padding: 2px 0 4px 8px;
}

.prop-values :deep(.search) {
    height: 22px;
    padding: 0 6px;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    background-color: var(--bg-primary);
    font-size: var(--font-size-xs) !important;
}

.prop-values :deep(.search:focus) {
    border-color: var(--primary);
}

.prop-values :deep(.search::placeholder) {
    color: var(--text-tertiary);
}

/* TagBadge takes its host's text size and line height, which here is the body's: chips that
   tower over the panel's 12px rows. Pinned to the panel's own scale instead. */
.prop-values :deep(.tag-badge) {
    font-size: var(--font-size-xs);
    line-height: 18px;
}
.reco-count input {
    width: 48px;
    font-size: 13px;
    border: 1px solid var(--border-color);
    border-radius: 3px;
    padding: 0 4px;
}
.reco-vectors select {
    max-width: 260px;
    font-size: 12px;
}
</style>