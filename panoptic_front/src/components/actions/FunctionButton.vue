<script setup lang="ts">
import { ref } from 'vue';
import { ActionContext } from '@/data/models';
import { useProjectStore } from '@/data/stores/projectStore';

const project = useProjectStore()

const props = defineProps<{
    fnc: string
    context: ActionContext
}>()

const loading = ref(false)

async function call() {
    if (loading.value) return

    loading.value = true
    await project.call({ function: props.fnc, context: props.context })
    loading.value = false
}
</script>

<template>
    <div class="d-flex flex-center">
        <div v-if="loading" class="spinner-border spinner-border-sm text-primary me-1" role="status">
            <span class="visually-hidden">Loading...</span>
        </div>
        <div class="bbb" @click="call">{{ props.fnc }}</div>
    </div>
</template>

<style scoped>
</style>