<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useMediaStore } from '@/data/stores/mediaStore'
import { useActionStore } from '@/data/stores/actionStore'
import ActionSelectFlat from '../actions/ActionSelectFlat.vue'
import ComputeVectorButton from './ComputeVectorButton.vue'
import SettingsSection from './SettingsSection.vue'
import SettingsButton from './SettingsButton.vue'
import TypeCard from './TypeCard.vue'

const media = useMediaStore()
const actions = useActionStore()

const create = ref(false)

onMounted(() => media.updateVectorStats())
</script>

<template>
    <SettingsSection :title="$t('modals.settings.registeredVectorTypes')" :hint="$t('modals.settings.vectorHint')">
        <template #actions>
            <SettingsButton v-if="actions.hasVectorFunction" variant="primary" icon="bi-plus-lg" :disabled="create" @click="create = true">
                {{ $t('modals.settings.createNewVectorType') }}
            </SettingsButton>
        </template>

        <div v-if="create" class="create">
            <h3>{{ $t('modals.settings.createNewVectorType') }}</h3>
            <ActionSelectFlat action="vector_type" :size="14" @cancel="create = false" @added="media.updateVectorTypes()" />
        </div>

        <TypeCard v-for="vecType in media.vectorTypes" :key="vecType.id" :count="media.vectorCount(vecType.id)"
            :total="media.vectorStats.contentCount" :loading="!media.vectorStatsFetched" :running="!!media.vectorTask(vecType.id)"
            :delete-question="$t('modals.settings.deleteVectorType')" :remove="() => media.deleteVectorType(vecType.id)">
            <template #name>
                {{ vecType.source }}
                <span class="id num">#{{ vecType.id }}</span>
            </template>
            <template #details>
                <span v-for="(value, key) in vecType.params" :key="key" class="chip">
                    <span class="text-secondary">{{ key }}</span>&nbsp;
                    <span :class="{ num: typeof value === 'number' }">{{ value }}</span>
                </span>
            </template>
            <template #actions="{ missing }">
                <span v-if="media.vectorTask(vecType.id)" class="computing">
                    <span class="spinner-border spinner-border-sm" />{{ $t('modals.settings.computing') }}
                </span>
                <ComputeVectorButton v-else-if="missing" :vector-type="vecType" />
            </template>
        </TypeCard>
        <div v-if="!media.vectorTypes.length" class="empty">{{ $t('modals.settings.noVectorType') }}</div>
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
    margin: 0;
    font-size: 14px;
    font-weight: var(--font-weight-semibold);
}

.id {
    font-size: 12px;
    font-weight: var(--font-weight-normal);
    color: var(--text-tertiary);
}

.computing {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-height: 28px;
    font-size: 13px;
    color: var(--text-secondary);
}

.empty {
    padding: 24px;
    font-size: 13px;
    text-align: center;
    color: var(--text-secondary);
}
</style>
