<script setup lang="ts">
// Per-view filter row — bind toggle, instance/image mode, text search, filter,
// group, sort. Rendered inside each ViewPanel (M4) and bound to that view's
// collection, so split views can filter independently. The bind toggle shares /
// splits the collection between the two views.
import { computed, provide, watch } from 'vue'
import { useDataStore } from '@/data/stores/dataStore'
import { viewModalScopeKey } from '@/data/composables/viewModal'
import TextSearchInput from '@/components/inputs/TextSearchInput.vue'
import FilterForm from '@/components/forms/FilterForm.vue'
import GroupForm from '@/components/forms/GroupForm.vue'
import SortForm from '@/components/forms/SortForm.vue'
import ImageInstanceDropdown from '@/components/layoutpanels/ImageInstanceDropdown.vue'
import { useCurrentTab } from '@/data/composables/useCurrentTab'
import { rowKindKey } from '@/data/composables/useRows'
import WithToolTip from '@/components/tooltips/withToolTip.vue'

const props = defineProps<{ viewIndex: number }>()

provide(viewModalScopeKey, props.viewIndex)

const tab = useCurrentTab()
const collection = computed(() => tab.value?.collectionForView(props.viewIndex) ?? null)
provide(rowKindKey, () => collection.value?.rowKind ?? 'instance')
// Folder and tag counts follow the level of the first pane's collection.
if (props.viewIndex === 0) {
    const data = useDataStore()
    watch(() => collection.value?.rowKind ?? 'instance', level => data.setCountsLevel(level), { immediate: true })
}
const splitView = computed(() => tab.value?.state.splitView ?? false)
const bound = computed(() => tab.value?.isBound() ?? true)

function toggleBind() {
    tab.value?.toggleBind()
}
</script>

<template>
    <div class="filter-row" v-if="tab && collection">
        <!-- Bind / unbind the two views' filters. Only meaningful when split. -->
        
        <WithToolTip v-if="splitView"
            :message="bound ? 'Views share one filter — click to give each its own' : 'Views filter independently — click to bind them'">
            <div class="bb" :class="{ bound }" @click="toggleBind">
                <i :class="bound ? 'bi bi-link-45deg' : 'bi bi-unlock'"></i>
            </div>
        </WithToolTip>

        <ImageInstanceDropdown :tab="tab" :collection="collection" />
        <TextSearchInput :tab="tab" :collection="collection" />
        <FilterForm :tab="tab" :collection="collection" />
        <GroupForm :manager="collection.groupManager" />
        <SortForm :manager="collection.sortManager" />
    </div>
</template>

<style scoped>
/* Same height as the chips (26px) for every + button in the row, 2px from what precedes it */
.filter-row :deep(.plus-btn) {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    height: 26px;
    padding: 0 5px;
    margin-left: 2px;
    border-radius: 2px;
}
.filter-row :deep(.plus-btn) .bi {
    line-height: 1;
}

.filter-row {
    display: flex;
    color: rgb(33, 37, 41);
    align-items: center;
    flex-wrap: wrap;
    /* Clear separation between the controls (search, filter, group, sort);
       each label stays tight with its own + button. */
    gap: 4px 6px;
    padding: 3px 6px;
}

.bind-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 24px;
    height: 24px;
    border: none !important;
    background: none;
    border-radius: var(--radius-sm);
    color: var(--text-tertiary);
    font-size: 15px;
    line-height: 1;
    cursor: pointer;
    transition: background-color var(--transition-fast), color var(--transition-fast);
}

.bind-btn:hover {
    background-color: var(--hover-bg);
    color: var(--text-primary);
}

.bind-btn.bound {
    background-color: var(--primary-light);
    color: var(--primary);
}
</style>
