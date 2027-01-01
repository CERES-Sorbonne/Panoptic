<script setup lang="ts">
import { computed, ref } from 'vue';
import { FileSource, FileSourceStatus, Folder } from '@/data/models';
import Dropdown from './Dropdown.vue';
import NumText from '@/components/utils/NumText.vue';
import { i18n } from '@/locales/i18n';
import { useDataStore } from '@/data/stores/dataStore';
import { useProjectStore } from '@/data/stores/projectStore';
import { confirmDialog } from '@/data/stores/confirmStore';
import { getFolderChildren, sourcePlace } from '@/utils/folders';

const data = useDataStore()
const project = useProjectStore()

const props = defineProps<{
    source: FileSource
    /** its root folder, if it still has one */
    root?: Folder
    /** its last scan and its missing files, null until they are read */
    status: FileSourceStatus | null
    /** a job is reading it: no need to start another one */
    busy: boolean
    /** its removal is under way */
    deleting?: boolean
}>()

const emit = defineEmits(['show', 'hide', 'only'])

const subfolders = computed(() => props.root ? getFolderChildren(props.root.id).length : 0)

const testStatus = ref<'idle' | 'checking' | 'connected' | 'error'>('idle')

const testLabel: Record<typeof testStatus.value, string> = {
    idle: 'Test connection',
    checking: 'Testing…',
    connected: 'Connected',
    error: 'Connection failed',
}

async function testConnection() {
    testStatus.value = 'checking'
    const res = await project.call({ function: 'iiif.test', context: { uiInputs: { url: props.source.rootUrl } } })
    testStatus.value = res?.kind === 'value' && res.value.success ? 'connected' : 'error'
}

function onShow() {
    testStatus.value = 'idle'
    emit('show')
}

function resyncFileSource(hide: () => void) {
    data.resyncFileSource(props.source.id)
    hide()
}

async function deleteFileSource(hide: () => void) {
    hide()
    const place = sourcePlace(props.source)
    const ok = await confirmDialog({
        subject: props.source.rootUrl ?? place.name,
        subjectIcon: props.source.dtype === 'iiif' ? 'bi-globe2' : 'bi-hdd',
        message: i18n.global.t('main.nav.fileSources.del_alert'),
        emphasis: i18n.global.t('modals.confirm.delete_source.warning'),
        details: i18n.global.t('modals.confirm.delete_source.details'),
        confirmLabel: i18n.global.t('main.nav.fileSources.del'),
        variant: 'danger',
        icon: 'bi-trash3',
    })
    if (ok) {
        await data.deleteFileSource(props.source.id)
    }
}
</script>

<template>
    <Dropdown :teleport="true" @show="onShow" @hide="emit('hide')">
        <template #button><span class="source-act"><i class="bi bi-three-dots"></i></span></template>
        <template #popup="{ hide }">
            <div class="project-menu">
                <div class="info-row">
                    <div class="info-path">{{ source.rootUrl }}</div>
                    <NumText v-if="root" keypath="main.nav.folders.subfolders" :values="{ count: subfolders }"
                        :plural="subfolders" />
                    <template v-if="status && !busy">
                        <div v-if="!status.lastScan">{{ $t('main.nav.fileSources.sync.neverSynced') }}</div>
                        <div v-else-if="status.lastScan.error === 'stopped'">{{ $t('main.nav.fileSources.sync.stopped') }}</div>
                        <div v-else-if="status.lastScan.error" class="text-danger">{{ status.lastScan.error }}</div>
                        <div v-else-if="status.lastScan.finishedAt"><NumText keypath="main.nav.fileSources.sync.lastSynced" :values="{
                            date: new Date(status.lastScan.finishedAt).toLocaleString()
                        }" /></div>
                        <div v-if="status.missing.length"><NumText keypath="main.nav.fileSources.sync.missing" :values="{
                            count: status.missing.length.toLocaleString()
                        }" :plural="status.missing.length" /></div>
                    </template>
                </div>
                <div v-if="root" class="menu-item" @click="emit('only'); hide()">
                    <i class="bi bi-funnel"></i>
                    <span>{{ $t('main.nav.fileSources.show_only') }}</span>
                </div>
                <div v-if="source.dtype === 'iiif'" class="menu-item" @click="testConnection()">
                    <i class="bi bi-plug"></i>
                    <span>{{ testLabel[testStatus] }}</span>
                </div>
                <div v-if="!busy" class="menu-item" @click="resyncFileSource(hide)">
                    <i class="bi bi-arrow-clockwise"></i>
                    <span>{{ $t('main.nav.fileSources.sync.resync') }}</span>
                </div>
                <div v-if="!deleting" class="menu-item" @click="deleteFileSource(hide)">
                    <i class="bi bi-trash"></i>
                    <span>{{ $t('main.nav.fileSources.del') }}</span>
                </div>
            </div>
        </template>
    </Dropdown>
</template>

<style scoped>
/* Same look as the folder rows' menu button (FolderOptionDropdown .folder-act) */
.source-act {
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

.source-act:hover {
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
