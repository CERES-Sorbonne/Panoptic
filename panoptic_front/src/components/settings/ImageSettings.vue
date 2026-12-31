<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { ImageStats, ImageType, isJobActive } from '@/data/models'
import { apiAddImageType, apiDeleteImageType, apiGetImageStats, apiGetImageTypes, apiStartAction, apiUpdateImageType } from '@/data/api/projectApi'
import { useProjectStore } from '@/data/stores/projectStore'
import SettingsSection from './SettingsSection.vue'
import SettingsButton from './SettingsButton.vue'
import TypeCard from './TypeCard.vue'

const FORMATS = ['jpeg', 'webp', 'png']
const POLL_MS = 2000

const project = useProjectStore()

const imageTypes = ref<ImageType[]>()
// Loaded apart from the types, which show without waiting for the counts
const stats = ref<ImageStats>()

const showCreate = ref(false)
const creating = ref(false)
const newType = reactive({ name: '', format: 'jpeg', size: 256, atImport: true })

// Generation in progress. The task does not say which types it fills.
const task = computed(() => project.jobs.find(j => j.key === 'GenerateThumbnailsTask' && isJobActive(j)) ?? null)
// The generate request is in flight: the task is not in the list yet
const requested = ref(false)
const busy = computed(() => requested.value || task.value !== null)

const someMissing = computed(() => {
    const s = stats.value
    return !!s && (s.small < s.contents || !!imageTypes.value?.some(t => t.atImport && (s.types[t.id] ?? 0) < s.contents))
})

async function loadTypes() {
    imageTypes.value = await apiGetImageTypes()
}

async function loadStats() {
    stats.value = await apiGetImageStats()
}

async function deleteType(id: number) {
    await apiDeleteImageType(id)
    await loadTypes()
}

async function toggleAtImport(type: ImageType) {
    await apiUpdateImageType(type.id, type.name, !type.atImport)
    await loadTypes()
}

async function generate(typeId?: number) {
    if (busy.value) return
    requested.value = true
    try {
        await apiStartAction('thumbnails.generate', typeId == undefined ? {} : { type_ids: [typeId] })
    } finally {
        requested.value = false
    }
}

async function createType() {
    if (!newType.name.trim() || creating.value) return
    creating.value = true
    try {
        await apiAddImageType({
            name: newType.name.trim(),
            format: newType.format,
            maxWidth: newType.size || null,
            maxHeight: newType.size || null,
            atImport: newType.atImport,
        })
        await loadTypes()
        Object.assign(newType, { name: '', format: 'jpeg', size: 256, atImport: true })
        showCreate.value = false
    } finally {
        creating.value = false
    }
}

// Follow the counts while thumbnails are generated, and read them a last time at the end
let poll: ReturnType<typeof setInterval> | undefined
watch(() => task.value !== null, (running, wasRunning) => {
    clearInterval(poll)
    if (running) poll = setInterval(loadStats, POLL_MS)
    else if (wasRunning) loadStats()
}, { immediate: true })

onMounted(() => {
    loadTypes()
    loadStats()
})
onUnmounted(() => clearInterval(poll))
</script>

<template>
    <SettingsSection :title="$t('modals.settings.thumbnailStorage')" :hint="$t('modals.settings.thumbnailHint')">
        <template #actions>
            <SettingsButton icon="bi-arrow-clockwise" :loading="busy" :disabled="!someMissing" @click="generate()">
                {{ $t(busy ? 'modals.settings.generating' : 'modals.settings.generateImages') }}
            </SettingsButton>
            <SettingsButton variant="primary" icon="bi-plus-lg" :disabled="showCreate" @click="showCreate = true">
                {{ $t('modals.settings.createNewImageType') }}
            </SettingsButton>
        </template>

        <form v-if="showCreate" class="create" @submit.prevent="createType" @keydown.esc.stop="showCreate = false">
            <h3>{{ $t('modals.settings.createNewImageType') }}</h3>
            <div class="fields">
                <label class="field">
                    <span>{{ $t('modals.settings.name') }}</span>
                    <input v-model="newType.name" type="text" autofocus />
                </label>
                <label class="field">
                    <span>{{ $t('modals.settings.format') }}</span>
                    <select v-model="newType.format">
                        <option v-for="f in FORMATS" :key="f" :value="f">{{ f }}</option>
                    </select>
                </label>
                <label class="field">
                    <span>{{ $t('modals.settings.maxSize') }} (px)</span>
                    <input v-model.number="newType.size" type="number" step="1" min="1" />
                </label>
            </div>
            <label class="form-check form-switch auto">
                <input v-model="newType.atImport" class="form-check-input" type="checkbox" role="switch" />
                <span>{{ $t('modals.settings.autoOnImport') }}</span>
            </label>
            <div class="buttons">
                <SettingsButton @click="showCreate = false">{{ $t('modals.settings.cancel') }}</SettingsButton>
                <SettingsButton variant="primary" :loading="creating" :disabled="!newType.name.trim()" @click="createType">
                    {{ $t('modals.settings.create') }}
                </SettingsButton>
            </div>
        </form>

        <TypeCard v-for="type in imageTypes" :key="type.id" :count="stats?.types[type.id] ?? 0" :total="stats?.contents ?? 0"
            :loading="!stats" :running="busy" :delete-question="$t('modals.settings.deleteImageType')" :remove="() => deleteType(type.id)">
            <template #name>{{ type.name }}</template>
            <template #details>
                <span class="chip">{{ type.format }}</span>
                <span v-if="type.maxWidth" class="chip"><span class="num">{{ type.maxWidth }}</span> px</span>
                <span v-else class="chip">{{ $t('modals.settings.originalSize') }}</span>
            </template>
            <template #actions="{ missing }">
                <label class="form-check form-switch auto">
                    <input class="form-check-input" type="checkbox" role="switch" :checked="type.atImport" @change="toggleAtImport(type)" />
                    <span>{{ $t('modals.settings.autoOnImport') }}</span>
                </label>
                <SettingsButton v-if="missing" icon="bi-arrow-clockwise" :disabled="busy" @click="generate(type.id)">
                    {{ $t('modals.settings.generate') }}
                </SettingsButton>
            </template>
        </TypeCard>
        <div v-if="imageTypes?.length === 0" class="empty">{{ $t('modals.settings.noImageType') }}</div>
    </SettingsSection>
</template>

<style scoped>
.create {
    padding: 14px 16px;
    background: var(--bg-secondary);
    border: 1px solid var(--island-border);
    border-radius: var(--island-radius);
}

h3 {
    margin: 0 0 10px;
    font-size: 14px;
    font-weight: var(--font-weight-semibold);
}

.fields {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
}

.field {
    display: flex;
    flex: 1 1 140px;
    flex-direction: column;
    gap: 4px;
    font-size: 12px;
    color: var(--text-secondary);
}

.field input,
.field select {
    width: 100%;
    height: 30px;
    padding: 2px 8px;
    font-size: 13px;
    color: var(--text-color);
    background: var(--island-surface);
    border: 1px solid var(--island-border);
    border-radius: 6px;
}

.field input:focus,
.field select:focus {
    border-color: var(--focus-ring);
    outline: none;
}

.create .auto {
    margin-top: 12px;
}

.auto {
    display: flex;
    align-items: center;
    gap: 6px;
    min-height: 28px;
    margin: 0;
    font-size: 13px;
    cursor: pointer;
}

.auto .form-check-input {
    margin-top: 0;
    cursor: pointer;
}

.buttons {
    display: flex;
    justify-content: flex-end;
    gap: 8px;
}

.empty {
    padding: 24px;
    font-size: 13px;
    text-align: center;
    color: var(--text-secondary);
}
</style>
