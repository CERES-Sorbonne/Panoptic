<script setup lang="ts">
import { computed } from 'vue'
import Dropdown from '@/components/dropdowns/Dropdown.vue'
import wTT from '@/components/tooltips/withToolTip.vue'
import NumText from '@/components/utils/NumText.vue'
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
const isFiles = computed(() => kind.value === 'file')
const isSubimages = computed(() => kind.value === 'subimage')
// Totals per level (`/counts`); null until loaded.
const counts = computed(() => data.levelCounts)

async function updateSha1Mode(value: boolean) {
    if (kind.value !== 'instance') await collection.value.setRowKind('instance')
    collection.value.setSha1Mode(value, true)
}

function showFiles() {
    collection.value.setRowKind('file')
}

function showSubimages() {
    collection.value.setRowKind('subimage')
}

// Subimages are made by plugins: the level is offered once the project has some (or while a
// collection still shows them).
const hasSubimages = computed(() => (counts.value?.subimages ?? 0) > 0 || isSubimages.value)

const icon = computed(() => isFiles.value ? 'bi bi-file-earmark-image'
    : isSubimages.value ? 'bi bi-crop'
    : collection.value.sha1Mode ? 'bi bi-images' : 'bi bi-image')

</script>

<template>
    <Dropdown placement="bottom-start">
        <template #button>
            <wTT message="main.menu.image_instance_mode_tooltip">
                <div class="bb">
                    <i :class="icon"></i>
                </div>
            </wTT>
        </template>
        <template #popup="{ hide }">
            <div class="mode-menu">
                <div
                    class="mode-option"
                    :class="{ selected: kind === 'instance' && !collection.sha1Mode }"
                    @click="updateSha1Mode(false); hide()"
                >
                    <i class="bi bi-image"></i><span>{{ $t('main.rows.instances') }}</span>
                    <span v-if="counts" class="num count">{{ counts.instances.toLocaleString() }}</span>
                </div>
                <div
                    class="mode-option"
                    :class="{ selected: kind === 'instance' && collection.sha1Mode }"
                    @click="updateSha1Mode(true); hide()"
                >
                    <i class="bi bi-images"></i><span>{{ $t('main.rows.stacked') }}</span>
                </div>
                <div
                    class="mode-option"
                    :class="{ selected: isFiles }"
                    @click="showFiles(); hide()"
                >
                    <i class="bi bi-file-earmark-image"></i><span>{{ $t('main.rows.files') }}</span>
                    <span v-if="counts" class="num count">{{ counts.files.toLocaleString() }}</span>
                </div>
                <div
                    v-if="hasSubimages"
                    class="mode-option"
                    :class="{ selected: isSubimages }"
                    @click="showSubimages(); hide()"
                >
                    <i class="bi bi-crop"></i><span>{{ $t('main.rows.subimages') }}</span>
                    <span v-if="counts" class="num count">{{ (counts.subimages ?? 0).toLocaleString() }}</span>
                </div>
                <div v-if="counts" class="counts-note">
                    <NumText keypath="main.rows.files_with_instance"
                        :values="{ count: counts.filesWithInstance.toLocaleString(), total: counts.files.toLocaleString() }" />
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

.counts-note {
    padding: 4px 10px 2px 8px;
    border-top: 1px solid var(--border-color);
    margin-top: 3px;
    font-size: 12px;
    color: var(--text-secondary);
    white-space: nowrap;
}

.mode-option.selected {
    color: var(--primary);
}
</style>
