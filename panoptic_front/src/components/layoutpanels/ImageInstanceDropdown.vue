<script setup lang="ts">
import { computed } from 'vue'
import Dropdown from '@/components/dropdowns/Dropdown.vue'
import wTT from '@/components/tooltips/withToolTip.vue'
import { TabManager } from '@/core/TabManager';
import { CollectionManager } from '@/core/CollectionManager';
import { useDataStore } from '@/data/stores/dataStore'

const props = defineProps<{
    tab: TabManager
    collection?: CollectionManager
}>()

const data = useDataStore()
const collection = computed(() => props.collection ?? props.tab.collection)
const kind = computed(() => collection.value.rowKind)
const isFiles = computed(() => kind.value === 'content')
const isSubcontents = computed(() => kind.value === 'subcontent')
// Totals per level (`/counts`); null until loaded.
const counts = computed(() => data.levelCounts)

async function updateStacked(value: boolean) {
    if (kind.value !== 'instance') await collection.value.setRowKind('instance')
    collection.value.setStacked(value, true)
}

function showFiles() {
    collection.value.setRowKind('content')
}

function showSubcontents() {
    collection.value.setRowKind('subcontent')
}

// Subcontents are made by plugins: the level is offered once the project has some (or while a
// collection still shows them).
const hasSubcontents = computed(() => (counts.value?.subcontents ?? 0) > 0 || isSubcontents.value)

const icon = computed(() => isFiles.value ? 'bi bi-file-earmark-image'
    : isSubcontents.value ? 'bi bi-crop'
    : collection.value.stacked ? 'bi bi-images' : 'bi bi-image')

// The current mode's name, next to its icon.
const label = computed(() => isFiles.value ? 'main.rows.contents'
    : isSubcontents.value ? 'main.rows.subcontents'
    : collection.value.stacked ? 'main.rows.stacked' : 'main.rows.instances')
</script>

<template>
    <Dropdown placement="bottom-start">
        <template #button>
            <wTT message="main.menu.image_instance_mode_tooltip">
                <div class="bb">
                    <i :class="icon"></i><span class="mode-label">{{ $t(label) }}</span>
                </div>
            </wTT>
        </template>
        <template #popup="{ hide }">
            <div class="mode-menu">
                <div
                    class="mode-option"
                    :class="{ selected: kind === 'instance' && !collection.stacked }"
                    @click="updateStacked(false); hide()"
                >
                    <i class="bi bi-image"></i><span>{{ $t('main.rows.instances') }}</span>
                    <span v-if="counts" class="num count">{{ counts.instances.toLocaleString() }}</span>
                </div>
                <div
                    class="mode-option"
                    :class="{ selected: kind === 'instance' && collection.stacked }"
                    @click="updateStacked(true); hide()"
                >
                    <i class="bi bi-images"></i><span>{{ $t('main.rows.stacked') }}</span>
                </div>
                <div
                    class="mode-option"
                    :class="{ selected: isFiles }"
                    @click="showFiles(); hide()"
                >
                    <i class="bi bi-file-earmark-image"></i><span>{{ $t('main.rows.contents') }}</span>
                    <span v-if="counts" class="num count">{{ counts.contents.toLocaleString() }}</span>
                </div>
                <div
                    v-if="hasSubcontents"
                    class="mode-option"
                    :class="{ selected: isSubcontents }"
                    @click="showSubcontents(); hide()"
                >
                    <i class="bi bi-crop"></i><span>{{ $t('main.rows.subcontents') }}</span>
                    <span v-if="counts" class="num count">{{ (counts.subcontents ?? 0).toLocaleString() }}</span>
                </div>
            </div>
        </template>
    </Dropdown>
</template>

<style scoped>
.tool-sm.mode-trigger {
    width: auto;
    gap: 3px;
    padding: 0 5px;
}

.mode-menu {
    padding: 3px;
}

.mode-option {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 4px 10px 4px 8px;
    border-radius: var(--radius-sm);
    cursor: pointer;
    white-space: nowrap;
    color: var(--text-secondary);
}

.mode-option:hover {
    background-color: var(--hover-bg);
    color: var(--text-primary);
}

.mode-option .count {
    margin-left: auto;
    padding-left: 12px;
    color: var(--text-secondary);
    font-size: 12px;
}

.mode-label {
    margin-left: 6px;
    white-space: nowrap;
}

.mode-option.selected {
    color: var(--primary);
}
</style>
