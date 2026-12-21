<script setup lang="ts">
import { ref } from 'vue';
import { VectorType } from '@/data/models';
import { useActionStore } from '@/data/stores/actionStore';
import SettingsButton from './SettingsButton.vue';

const props = defineProps<{
    vectorType: VectorType
}>()

const actions = useActionStore()
const loading = ref(false)

async function computeVectors() {
    loading.value = true
    try {
        await actions.callComputeVector(props.vectorType)
    } finally {
        loading.value = false
    }
}
</script>

<template>
    <SettingsButton icon="bi-cpu" :loading="loading" @click="computeVectors">{{ $t('modals.settings.calc') }}</SettingsButton>
</template>
