<script setup lang="ts">
import { ref } from 'vue';
import { FileSource, FileSourceStatus } from '@/data/models';
import Dropdown from './Dropdown.vue';
import NumText from '@/components/utils/NumText.vue';
import { i18n } from '@/locales/i18n';
import { useDataStore } from '@/data/stores/dataStore';
import { useProjectStore } from '@/data/stores/projectStore';
import { apiGetSourceStatus } from '@/data/api/projectApi';

const data = useDataStore()
const project = useProjectStore()

const props = defineProps<{
    source: FileSource
}>()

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

// its last scan and its missing files, read when the menu opens
const status = ref<FileSourceStatus>()
async function onShow() {
    testStatus.value = 'idle'
    status.value = await apiGetSourceStatus(props.source.id)
}

function resyncFileSource(hide: () => void) {
    data.resyncFileSource(props.source.id)
    hide()
}

function deleteFileSource(hide: () => void) {
    const ok = confirm(i18n.global.t("main.nav.fileSources.del_alert"))
    if (ok) {
        data.deleteFileSource(props.source.id)
    }
    hide()
}
</script>

<template>
    <Dropdown :teleport="true" @show="onShow">
        <template #button><i class="bi bi-three-dots-vertical base-hover"></i></template>
        <template #popup="{ hide }">
            <div class="project-menu">
                <template v-if="source.dtype === 'iiif'">
                    <div class="url-row" :title="source.rootUrl ?? ''">{{ source.rootUrl }}</div>
                    <div class="menu-item" @click="testConnection()">
                        <i class="bi bi-plug"></i>
                        <span>{{ testLabel[testStatus] }}</span>
                    </div>
                </template>
                <div class="sync-row" v-if="status?.lastScan?.finishedAt">
                    <div><NumText keypath="main.nav.fileSources.sync.lastSynced" :values="{
                        date: new Date(status.lastScan.finishedAt).toLocaleString()
                    }" /></div>
                    <div v-if="status.lastScan.error" class="text-danger">{{ status.lastScan.error }}</div>
                    <div v-if="status.missing.length"><NumText keypath="main.nav.fileSources.sync.missing" :values="{
                        count: status.missing.length
                    }" /></div>
                </div>
                <div class="sync-row" v-else>{{ $t('main.nav.fileSources.sync.neverSynced') }}</div>
                <div class="menu-item" @click="resyncFileSource(hide)">
                    <i class="bi bi-arrow-clockwise"></i>
                    <span>{{ $t('main.nav.fileSources.sync.resync') }}</span>
                </div>
                <div class="menu-item" @click="deleteFileSource(hide)">
                    <i class="bi bi-trash"></i>
                    <span>{{ $t('main.nav.fileSources.del') }}</span>
                </div>
            </div>
        </template>
    </Dropdown>
</template>

<style scoped>
.project-menu {
    padding: 3px;
}

.url-row {
    padding: 4px 10px 4px 8px;
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
    max-width: 280px;
    overflow-wrap: break-word;
}

.sync-row {
    padding: 4px 10px 4px 8px;
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
}

.menu-item {
    display: inline-flex;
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
