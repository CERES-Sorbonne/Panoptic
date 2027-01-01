<script setup lang="ts">
import { computed } from 'vue';
import { Folder } from '@/data/models';
import NumText from '@/components/utils/NumText.vue';
import { getFolderChildren } from '@/utils/folders';
import Dropdown from './Dropdown.vue';
import { i18n } from '@/locales/i18n';
import { useDataStore } from '@/data/stores/dataStore';
import { confirmDialog } from '@/data/stores/confirmStore';

const data = useDataStore()

const props = defineProps<{
    folder: Folder
}>()
const emit = defineEmits(['show', 'hide', 'only'])

const subfolders = computed(() => getFolderChildren(props.folder.id).length)

function reImport() {
    const sourceId = props.folder.sourceId
    if (data.fileSources[sourceId]?.dtype === 'iiif') data.resyncFileSource(sourceId)
    else data.addFolder(props.folder.path)
}

async function deleteFolder() {
    const ok = await confirmDialog({
        subject: props.folder.path || props.folder.name,
        subjectIcon: 'bi-folder',
        message: i18n.global.t('main.nav.folders.del_alert'),
        details: i18n.global.t('modals.confirm.delete_folder.details'),
        confirmLabel: i18n.global.t('main.nav.folders.del'),
        variant: 'danger',
        icon: 'bi-folder-x',
    })
    if (ok) {
        await data.deleteFolder(props.folder.id)
    }
}

</script>

<template>
    <Dropdown :teleport="true" @show="emit('show')" @hide="emit('hide')">
        <template #button><span class="folder-act"><i class="bi bi-three-dots"></i></span></template>
        <template #popup="{ hide }">
            <div class="project-menu">
                <div class="info-row">
                    <div v-if="folder.path" class="info-path">{{ folder.path }}</div>
                    <NumText keypath="main.nav.folders.subfolders" :values="{ count: subfolders }" :plural="subfolders" />
                </div>
                <div class="menu-item" @click="emit('only'); hide()">
                    <i class="bi bi-funnel"></i>
                    <span>{{ $t('main.nav.folders.show_only') }}</span>
                </div>
                <div class="menu-item" @click="reImport(); hide()">
                    <i class="bi bi-arrow-clockwise"></i>
                    <span>{{ $t('main.nav.folders.reimport') }}</span>
                </div>
                <div class="menu-item" @click="deleteFolder(); hide()">
                    <i class="bi bi-trash"></i>
                    <span>{{ $t('main.nav.folders.del') }}</span>
                </div>
            </div>
        </template>
    </Dropdown>
</template>

<style scoped>
/* Same look as the property row action buttons (PropertyOptions .prop-act) */
.folder-act {
    width: 20px;
    height: 20px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    border-radius: var(--radius-sm);
    font-size: 12px;
    color: var(--text-tertiary);
    cursor: pointer;
}

.folder-act:hover {
    background-color: var(--light-grey);
    color: var(--text-primary);
}

.project-menu {
    padding: 3px;
}

.info-row {
    max-width: 280px;
    margin-bottom: 3px;
    padding: 4px 10px 6px 8px;
    border-bottom: 1px solid var(--border-light);
    color: var(--text-tertiary);
    font-size: var(--font-size-xs);
}

.info-path {
    color: var(--text-secondary);
    overflow-wrap: anywhere;
}

.menu-item {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 4px 10px 4px 8px;
    border-radius: var(--radius-sm);
    cursor: pointer;
    white-space: nowrap;
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
    border: none;
    background: none;
    width: 100%;
    justify-content: flex-start;
}

.menu-item:hover {
    background-color: var(--hover-bg);
    color: var(--text-primary);
}
</style>
