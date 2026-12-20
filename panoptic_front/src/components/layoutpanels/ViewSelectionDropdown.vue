<script setup lang="ts">
import { computed } from 'vue'
import wTT from '@/components/tooltips/withToolTip.vue'
import Dropdown from '@/components/dropdowns/Dropdown.vue'
import { useCurrentTab } from '@/data/composables/useCurrentTab'
import { ViewType } from '@/data/models'

const props = defineProps<{
    viewIndex: number
}>()

const tab = useCurrentTab()

interface ViewOption {
    id: ViewType
    icon: string
    label: string
    tooltip: string
}

const viewOptions: ViewOption[] = [
    { id: 'tree', icon: 'grid-3x3-gap-fill', label: 'main.menu.grid_view', tooltip: 'main.menu.grid_tooltip' },
    { id: 'grid', icon: 'table', label: 'main.menu.table_view', tooltip: 'main.menu.table_tooltip' },
    { id: 'graph', icon: 'bar-chart', label: 'main.menu.graph_view', tooltip: 'main.menu.graph_tooltip' },
    { id: 'dendro', icon: 'diagram-3', label: 'main.menu.dendro_view', tooltip: 'main.menu.dendro_tooltip' },
    { id: 'map', icon: 'map', label: 'main.menu.map_view', tooltip: 'main.menu.map_tooltip' },
    { id: 'reco', icon: 'magic', label: 'main.menu.reco_view', tooltip: 'main.menu.reco_tooltip' },
    { id: 'group', icon: 'intersect', label: 'main.menu.group_view', tooltip: 'main.menu.cluster_tooltip' },
]

const currentView = computed(() => {
    const type = tab.value?.state.views[props.viewIndex]?.type ?? 'grid'
    // Legacy name of the group view, still present in persisted views.
    return type == 'cluster' ? 'group' : type
})

const activeOption = computed(() => {
    return viewOptions.find(opt => opt.id === currentView.value) ?? viewOptions[0]
})

function selectView(viewId: ViewType) {
    tab.value?.setViewType(props.viewIndex, viewId)
}

</script>

<template>
    <Dropdown placement="bottom-start" class="view-selection-dropdown">
        <template #button>
            <div class="view-button" :class="{ active: currentView === activeOption.id }">
                <wTT :message="activeOption.tooltip">
                    <i :class="'bi bi-' + activeOption.icon"></i>
                    <span class="view-label">{{ $t(activeOption.label) }}</span>
                </wTT>
            </div>
        </template>

        <template #popup="{ hide }">
            <div class="view-popup">
                <div
                    v-for="opt in viewOptions"
                    :key="opt.id"
                    class="view-popup-item"
                    :class="{ 'is-selected': currentView === opt.id }"
                    @click="selectView(opt.id); hide()"
                >
                    <span v-if="opt.icon" :class="'bi bi-' + opt.icon" class="me-2"></span>
                    <wTT :message="opt.tooltip">
                        {{ $t(opt.label) }}
                    </wTT>
                </div>
            </div>
        </template>
    </Dropdown>
</template>

<style scoped>
.view-selection-dropdown {
    display: inline-flex;
}

.view-button {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    height: 26px;
    padding: 0 var(--spacing-xs);
    background: none;
    border: none;
    border-radius: var(--radius-sm);
    color: var(--text-secondary);
    cursor: pointer;
    transition: background-color var(--transition-fast);
}

.view-button:hover {
    background-color: var(--hover-bg);
    color: var(--text-primary);
}

.view-label {
    margin-left: 6px;
    white-space: nowrap;
}

.view-popup {
    display: flex;
    flex-direction: column;
}

.view-popup-item {
    display: inline-flex;
    align-items: center;
    padding: 4px 8px;
    cursor: pointer;
    transition: background-color var(--transition-fast);
    white-space: nowrap;
}

.view-popup-item:hover {
    background-color: var(--hover-bg);
}

.view-popup-item.is-selected {
    color: var(--primary);
    font-weight: var(--font-weight-medium);
}
</style>
